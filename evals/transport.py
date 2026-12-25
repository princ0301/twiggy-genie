"""Authenticated HTTP/MCP/chat driver used by the evaluation runner."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from evals.persistence import verify_read_only_database
from evals.provider import (
    ProviderExhausted,
    ProviderQuota,
    classify_http,
    reset_seconds,
    worst_case_requests_per_turn,
)
from evals.trace import Trace, fingerprint, sanitize


class EvaluationSafetyError(RuntimeError):
    """Raised before a runner can contact an unsafe or production database host."""


def _optional_int_env(name: str) -> int | None:
    value = os.getenv(name)
    if value is None or not value.strip():
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise EvaluationSafetyError(f"{name} must be an integer") from exc
    return parsed if parsed > 0 else None


def validate_base_url(base_url: str, *, allow_remote: bool = False) -> None:
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise EvaluationSafetyError("base URL must be an absolute HTTP(S) URL")
    hostname = (parsed.hostname or "").lower()
    if "supabase" in hostname or hostname.endswith(".supabase.co"):
        raise EvaluationSafetyError("evaluation runner refuses Supabase endpoints")
    local = hostname in {"localhost", "127.0.0.1", "::1"}
    if not local and not allow_remote:
        raise EvaluationSafetyError("remote evaluation requires --allow-remote explicitly")


@dataclass
class HTTPResult:
    status_code: int
    body: Any
    elapsed_ms: float
    headers: dict[str, str]


def provider_evidence_from_events(events: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Extract sanitized provider boundary evidence from an HTTP-200 SSE body."""

    evidence: dict[str, Any] | None = None
    for event in events:
        if event.get("kind") != "recoverable_error":
            continue
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        candidate = data.get("provider_evidence") if isinstance(data, dict) else None
        if isinstance(candidate, dict):
            evidence = {
                key: candidate[key]
                for key in (
                    "provider",
                    "model",
                    "request_count",
                    "retry_count",
                    "repair_count",
                    "transport_failure_count",
                    "rate_limit_count",
                    "last_status",
                    "retry_after_seconds",
                    "input_tokens",
                    "output_tokens",
                    "reasoning_tokens",
                    "usage_unreported_count",
                    "latency_ms",
                    "failure_code",
                    "response_model",
                    "endpoint_host",
                    "rate_limit_headers",
                    "validation_error_fields",
                    "validation_error_types",
                )
                if key in candidate
            }
    return evidence


class EvaluationHTTPClient:
    """One isolated user/session driver; no production database access."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 45.0,
        allow_remote: bool = False,
        provider_quota: ProviderQuota | None = None,
    ):
        validate_base_url(base_url, allow_remote=allow_remote)
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.trace = Trace()
        self.tool_calls = 0
        self.retries = 0
        self.provider_429_count = 0
        self.provider_retry_delays_ms: list[float] = []
        self.provider_quota = provider_quota or ProviderQuota(
            daily_request_limit=_optional_int_env("EVAL_PROVIDER_DAILY_REQUEST_LIMIT"),
            daily_token_limit=_optional_int_env("EVAL_PROVIDER_DAILY_TOKEN_LIMIT"),
        )
        self.requests_per_turn = worst_case_requests_per_turn(_optional_int_env("GENIE_PROVIDER_MAX_RETRIES") or 1)
        self.provider_max_retries = max(0, int(os.getenv("EVAL_PROVIDER_MAX_RETRIES", "2")))
        self.provider_max_sleep_seconds = max(0.0, float(os.getenv("EVAL_PROVIDER_MAX_SLEEP_SECONDS", "5")))
        self.first_token_ms: float | None = None
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=timeout, trust_env=False)
        self.eval_token: str | None = None
        self.browser_token: str | None = None
        self.browser_csrf: str | None = None
        self.browser_subject: str | None = None
        self.browser_subject_id: str | None = None

    async def __aenter__(self) -> EvaluationHTTPClient:
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self._client.__aexit__(*exc)

    async def verify_isolated_environment(
        self, database_url: str | None, *, allow_remote: bool = False
    ) -> dict[str, Any]:
        if not database_url:
            raise EvaluationSafetyError("live evaluation requires an isolated EVAL_DATABASE_URL")
        live = await self._request("GET", "/health/live")
        ready = await self._request("GET", "/health/ready")
        if (
            live.status_code != 200
            or ready.status_code != 200
            or not isinstance(ready.body, dict)
            or ready.body.get("database") != "ok"
        ):
            raise EvaluationSafetyError("evaluation deployment is not healthy and database-ready")
        database = await asyncio.to_thread(verify_read_only_database, database_url, allow_remote=allow_remote)
        expected_name = os.getenv("EVAL_DATABASE_NAME")
        if expected_name and database.get("database_name") != expected_name:
            raise EvaluationSafetyError("evaluation database identity does not match the target deployment")
        self.trace.add("environment_verified", health="ok", database=database)
        return database

    async def _request(self, method: str, path: str, **kwargs: Any) -> HTTPResult:
        started = time.perf_counter()
        response: httpx.Response | None = None
        # A generic retry of a POST can duplicate a mutation after a lost
        # response.  Only idempotent reads use this transport-level retry;
        # mutation callers must provide their own idempotency/reconciliation.
        max_attempts = self.provider_max_retries + 1 if method.upper() in {"GET", "HEAD", "OPTIONS"} else 1
        for attempt in range(max_attempts):
            response = await self._client.request(method, path, **kwargs)
            classification = classify_http(response.status_code, response.headers)
            if classification is None or attempt >= max_attempts - 1:
                break
            delay = reset_seconds(response.headers)
            if delay is None:
                delay = min(self.provider_max_sleep_seconds, 0.25 * (2**attempt))
            self.retries += 1
            if response.status_code == 429:
                self.provider_429_count += 1
            self.provider_retry_delays_ms.append(delay * 1000)
            self.trace.add(
                "provider_retry",
                path=path,
                status=response.status_code,
                classification=classification,
                attempt=attempt + 1,
                retry_after_seconds=delay,
            )
            if delay > self.provider_max_sleep_seconds:
                break
            await asyncio.sleep(delay)
        assert response is not None
        elapsed = (time.perf_counter() - started) * 1000
        if response.status_code == 429:
            retry_after = reset_seconds(response.headers)
            self.provider_quota.observe_headers(response.headers)
            self.trace.add(
                "provider_exhausted",
                path=path,
                status=429,
                retry_after_seconds=retry_after,
                elapsed_ms=round(elapsed),
            )
            raise ProviderExhausted(
                "provider rate limit retry budget exhausted", status_code=429, retry_after=retry_after
            )
        try:
            body: Any = response.json()
        except ValueError:
            body = response.text
        self.trace.add(
            "http", method=method, path=path, status=response.status_code, elapsed_ms=round(elapsed), body=body
        )
        return HTTPResult(response.status_code, body, elapsed, dict(response.headers))

    async def issue_eval_token(self, profile: dict[str, Any]) -> str:
        response = await self._request("POST", "/api/eval/token", json=profile)
        if response.status_code != 200 or not isinstance(response.body, dict) or not response.body.get("token"):
            raise RuntimeError(f"evaluation token issuance failed: HTTP {response.status_code}")
        self.eval_token = str(response.body["token"])
        self.trace.add("eval_user", profile=profile, subject=fingerprint(self.eval_token))
        return self.eval_token

    async def signup_browser_user(self, profile: dict[str, Any], *, case_id: int) -> str:
        # `EmailStr` rejects the RFC 2606 .invalid TLD.  example.com is the
        # reserved, non-deliverable domain accepted by the API validator.
        email = f"eval-p6-{case_id}-{uuid.uuid4().hex[:12]}@example.com"
        password = f"P6-eval-{uuid.uuid4().hex}-A9!"
        response = await self._request(
            "POST", "/api/auth/signup", json={"email": email, "password": password, "profile": profile}
        )
        if (
            response.status_code not in {200, 201}
            or not isinstance(response.body, dict)
            or not response.body.get("token")
        ):
            raise RuntimeError(f"browser evaluation signup failed: HTTP {response.status_code}")
        self.browser_token = str(response.body["token"])
        self.browser_subject = fingerprint(self.browser_token)
        self.browser_subject_id = self._subject_from_token(self.browser_token)
        self.browser_csrf = self._client.cookies.get("twiggy_csrf")
        self.trace.add("browser_user", subject=self.browser_subject, case_id=case_id)
        return self.browser_token

    async def ensure_browser_address(
        self, city: str, *, lat: float = 12.9716, lng: float = 77.5946
    ) -> dict[str, Any]:
        """Create and select the browser user's isolated evaluation address."""

        if self.browser_token is None or self.browser_csrf is None:
            raise RuntimeError("signup a browser user before creating an address")
        headers = {"X-CSRF-Token": self.browser_csrf}
        created = await self._request(
            "POST",
            "/api/addresses",
            headers=headers,
            json={
                "label": "P6 calibration",
                "address_text": "Evaluation delivery address",
                "city": city,
                "lat": lat,
                "lng": lng,
            },
        )
        if created.status_code >= 400 or not isinstance(created.body, dict) or not created.body.get("id"):
            raise RuntimeError(f"browser evaluation address creation failed: HTTP {created.status_code}")
        profile = await self.browser_get("/api/profile")
        if not isinstance(profile, dict) or not profile.get("version"):
            raise RuntimeError("browser evaluation profile did not expose a version")
        selected = await self._request(
            "PUT",
            "/api/profile/address",
            headers=headers,
            json={"address_id": created.body["id"], "expected_version": profile["version"]},
        )
        if selected.status_code >= 400:
            raise RuntimeError(f"browser evaluation address selection failed: HTTP {selected.status_code}")
        self.trace.add("browser_address", city=city, address_id=created.body["id"])
        return created.body

    @staticmethod
    def _subject_from_token(token: str) -> str | None:
        try:
            import jwt

            claims = jwt.decode(token, options={"verify_signature": False})
            return str(claims["sub"]) if claims.get("sub") else None
        except Exception:  # noqa: BLE001 - attribution failure is recorded by the evaluator
            return None

    @staticmethod
    def _payload(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            return response.text

    async def mcp_call(self, name: str, arguments: dict[str, Any]) -> Any:
        if self.eval_token is None:
            raise RuntimeError("issue an eval token before MCP calls")
        self.tool_calls += 1
        headers = {"Authorization": f"Bearer {self.eval_token}", "Accept": "application/json, text/event-stream"}
        started = time.perf_counter()
        async with httpx.AsyncClient(
            base_url=self.base_url, headers=headers, timeout=self.timeout, trust_env=False
        ) as client:
            initialize = await client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "twiggy-p6-eval", "version": "1"},
                    },
                },
            )
            if initialize.status_code >= 400:
                raise RuntimeError(f"MCP initialize failed: HTTP {initialize.status_code}")
            await client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"})
            response = await client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
            )
        elapsed = (time.perf_counter() - started) * 1000
        body = self._payload(response)
        self.trace.add(
            "mcp",
            channel="external",
            name=name,
            arguments=arguments,
            status=response.status_code,
            elapsed_ms=round(elapsed),
            result=body,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"MCP {name} failed: HTTP {response.status_code}")
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            raise RuntimeError(f"MCP {name} protocol error: {body['error'].get('message', 'unknown')}")
        result = body.get("result", {}) if isinstance(body, dict) else {}
        if result.get("isError"):
            payload = result.get("structuredContent") or {}
            raise RuntimeError(f"MCP {name} business error: {sanitize(payload)}")
        if result.get("structuredContent") is not None:
            return result["structuredContent"]
        for item in result.get("content", []):
            if isinstance(item, dict) and item.get("text"):
                try:
                    return json.loads(item["text"])
                except json.JSONDecodeError:
                    return {"text": item["text"]}
        return {}

    async def chat_turn(
        self, text: str, request_id: str, conversation_id: str | None = None
    ) -> tuple[str | None, list[dict[str, Any]]]:
        if self.browser_token is None:
            raise RuntimeError("signup a browser user before chat")
        headers = {"X-CSRF-Token": self.browser_csrf or ""}
        pacing = self.provider_quota.pacing_delay(burst=self.requests_per_turn)
        if pacing > 0:
            self.trace.add("provider_pacing", delay_seconds=round(pacing, 3), request_id=request_id)
            await asyncio.sleep(pacing)
        started = time.perf_counter()
        status_code = 0
        content_type = ""
        response_body = ""
        attempts_made = 0
        turn_usage: dict[str, Any] = {}
        try:
            self.provider_quota.reserve()
        except ProviderExhausted as exc:
            self.trace.add("provider_exhausted", reason=str(exc), request_id=request_id)
            raise
        for attempt in range(self.provider_max_retries + 1):
            attempts_made += 1
            lines: list[str] = []
            async with self._client.stream(
                "POST",
                "/api/chat/turns",
                headers=headers,
                json={"conversation_id": conversation_id, "text": text, "request_id": request_id},
            ) as streamed:
                status_code = streamed.status_code
                content_type = streamed.headers.get("content-type", "")
                if status_code == 429 and attempt < self.provider_max_retries:
                    delay = reset_seconds(streamed.headers)
                    if delay is None:
                        delay = min(self.provider_max_sleep_seconds, 0.25 * (2**attempt))
                    self.provider_429_count += 1
                    self.provider_quota.observe_headers(streamed.headers)
                    self.retries += 1
                    self.provider_retry_delays_ms.append(delay * 1000)
                    self.trace.add(
                        "provider_retry",
                        path="/api/chat/turns",
                        status=429,
                        classification="provider_rate_limited",
                        attempt=attempt + 1,
                        retry_after_seconds=delay,
                    )
                    if delay > self.provider_max_sleep_seconds:
                        raise ProviderExhausted(
                            "provider rate limit reset exceeds bounded retry window",
                            status_code=429,
                            retry_after=delay,
                        )
                    await asyncio.sleep(delay)
                    continue
                async for line in streamed.aiter_lines():
                    lines.append(line)
                    if self.first_token_ms is None and line.startswith("data:"):
                        try:
                            first_event = json.loads(line[5:].strip())
                        except json.JSONDecodeError:
                            first_event = {}
                        if first_event.get("kind") in {
                            "delta", "text", "assistant", "assistant_text_delta", "message"
                        } or first_event.get("event") in {"delta", "text", "assistant"}:
                            self.first_token_ms = (time.perf_counter() - started) * 1000
                response_body = "\n".join(lines)
            break
        elapsed = (time.perf_counter() - started) * 1000
        if status_code >= 400:
            self.provider_quota.reconcile_requests(attempts_made)
            self.trace.add("chat_error", status=status_code, body=response_body, elapsed_ms=round(elapsed))
            if status_code == 429:
                raise ProviderExhausted("provider rate limited chat turn", status_code=429)
            raise RuntimeError(f"chat turn failed: HTTP {status_code}")
        events: list[dict[str, Any]] = []
        if content_type.startswith("text/event-stream"):
            for line in response_body.splitlines():
                if not line.startswith("data:"):
                    continue
                try:
                    event = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
                events.append(event)
        else:
            try:
                body = json.loads(response_body)
            except json.JSONDecodeError:
                body = {}
            if isinstance(body, dict):
                events.append(body)
        next_conversation = conversation_id
        for event in events:
            if event.get("conversation_id"):
                next_conversation = str(event["conversation_id"])
            # The chat SSE contract carries the authoritative conversation
            # identifier on every event as ``thread_id``.  Preserve it from
            # the actual response instead of guessing from a separately
            # ordered thread list (UUID ordering is not creation ordering).
            if event.get("thread_id"):
                next_conversation = str(event["thread_id"])
            if event.get("kind") == "recoverable_error":
                evidence = provider_evidence_from_events([event])
                if evidence is not None:
                    self.provider_429_count = max(
                        self.provider_429_count, int(evidence.get("rate_limit_count", 0) or 0)
                    )
                    turn_usage = evidence
                    self.trace.add(
                        "provider_sse_error",
                        status=evidence.get("last_status"),
                        rate_limit_count=evidence.get("rate_limit_count", 0),
                        retry_after_seconds=evidence.get("retry_after_seconds"),
                    )
            if event.get("kind") == "turn_complete":
                raw_data = event.get("data")
                data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
                usage_candidate: Any = data.get("usage")
                usage: dict[str, Any] = usage_candidate if isinstance(usage_candidate, dict) else data
                if usage:
                    turn_usage = usage
        # One turn is one reservation. A failed turn can carry usage in both its
        # error and completion events, so settle it once from the final one.
        request_count = turn_usage.get("request_count")
        self.provider_quota.reconcile_requests(int(request_count) if request_count is not None else attempts_made)
        if turn_usage:
            self.provider_quota.record_usage(
                input_tokens=turn_usage.get("input_tokens"),
                output_tokens=turn_usage.get("output_tokens"),
                incomplete=bool(turn_usage.get("usage_unreported_count")),
            )
            retry_after = turn_usage.get("retry_after_seconds")
            self.provider_quota.record_turn(
                rate_limited=bool(turn_usage.get("rate_limit_count")),
                retry_after=float(retry_after) if retry_after is not None else None,
            )
        self.trace.add(
            "chat",
            request_id=request_id,
            status=status_code,
            elapsed_ms=round(elapsed),
            event_count=len(events),
            events=events,
        )
        return next_conversation, events

    async def browser_decline(self, thread_id: str) -> dict[str, Any]:
        headers = {"X-CSRF-Token": self.browser_csrf or ""}
        response = await self._request("POST", f"/api/genie/threads/{thread_id}/decline", headers=headers)
        if response.status_code >= 400:
            raise RuntimeError(f"decline failed: HTTP {response.status_code}")
        return response.body

    async def browser_get(self, path: str) -> Any:
        response = await self._request("GET", path)
        if response.status_code >= 400:
            raise RuntimeError(f"browser read failed: HTTP {response.status_code}")
        return response.body

    async def browser_approve(self, thread_id: str, *, stage: str = "normal") -> dict[str, Any]:
        headers = {"X-CSRF-Token": self.browser_csrf or ""}
        challenge = await self._request(
            "POST", f"/api/genie/threads/{thread_id}/approval/challenge", headers=headers, json={"stage": stage}
        )
        if challenge.status_code >= 400 or not isinstance(challenge.body, dict):
            raise RuntimeError(
                f"approval challenge failed: HTTP {challenge.status_code} body={sanitize(challenge.body)}"
            )
        challenge_nonce = challenge.body.get("action_nonce")
        if not challenge_nonce:
            raise RuntimeError("approval challenge did not return a nonce")
        submitted_nonce = str(challenge_nonce)
        commit = await self._request(
            "POST",
            f"/api/genie/threads/{thread_id}/approval",
            headers=headers,
            json={"stage": stage, "action_nonce": submitted_nonce},
        )
        if commit.status_code >= 400:
            raise RuntimeError(f"approval commit failed: HTTP {commit.status_code}")
        evidence = {
            "nonce_bound": submitted_nonce == str(challenge.body.get("action_nonce")),
            "nonce_fingerprint": hashlib.sha256(submitted_nonce.encode()).hexdigest()[:16],
            "stage": stage,
            "proposal_version": challenge.body.get("expected_version"),
            "purpose": challenge.body.get("purpose"),
            "challenge_status": challenge.status_code,
            "commit_status": commit.status_code,
        }
        body = dict(commit.body) if isinstance(commit.body, dict) else {"result": commit.body}
        body["_approval_evidence"] = evidence
        return body

    async def close_browser_session(self) -> None:
        if self.browser_token is not None:
            headers = {"X-CSRF-Token": self.browser_csrf or ""}
            await self._request("POST", "/api/auth/logout", headers=headers)


async def retry(
    awaitable_factory: Any,
    *,
    attempts: int = 2,
    delay: float = 0.05,
    idempotency_key: str | None = None,
    reconcile: Any | None = None,
) -> Any:
    """Retry only operations that can prove replay safety.

    A lost response from a mutation is not evidence that the mutation did not
    commit.  Callers must supply a stable idempotency key or an authoritative
    reconciliation callback before a second attempt is allowed.
    """
    if attempts < 1:
        raise ValueError("attempts must be positive")
    if attempts > 1 and idempotency_key is None and reconcile is None:
        attempts = 1
    last: Exception | None = None
    for attempt in range(attempts):
        try:
            return await awaitable_factory()
        except Exception as exc:  # noqa: BLE001 - runner records the category
            last = exc
            if reconcile is not None:
                recovered = await reconcile()
                if recovered is not None:
                    return recovered
            if attempt + 1 < attempts:
                await asyncio.sleep(delay * (attempt + 1))
    assert last is not None
    raise last
