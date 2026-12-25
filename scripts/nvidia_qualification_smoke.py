"""Run a small, sanitized live NVIDIA Build provider qualification smoke suite."""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import asdict

import httpx

from backend.config import Settings
from backend.genie_agent import OpenAICompatibleProvider, ProviderFailure, parse_provider_usage
from evals.intent_assertions import QUALIFICATION_CASES, check_intent
from evals.provider import quota_readiness


def _safe_headers(headers: httpx.Headers) -> dict[str, str]:
    names = (
        "retry-after",
        "x-ratelimit-limit-requests",
        "x-ratelimit-remaining-requests",
        "x-ratelimit-reset-requests",
        "x-ratelimit-limit-tokens",
        "x-ratelimit-remaining-tokens",
        "x-ratelimit-reset-tokens",
    )
    return {name: headers[name] for name in names if headers.get(name) is not None}


def _quota_header_names(headers: httpx.Headers) -> list[str]:
    """List quota-like header names (never values) so unknown schemes are noticed."""

    markers = ("limit", "quota", "retry-after", "credit")
    return sorted({name for name in headers if any(marker in name for marker in markers)})


def _stream_events(raw: bytes) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _stream_usage(raw: bytes) -> dict[str, int | None]:
    """Return the final cumulative usage chunk; missing usage stays ``None``."""

    reported = [event["usage"] for event in _stream_events(raw) if isinstance(event.get("usage"), dict)]
    return parse_provider_usage(reported[-1] if reported else None)


def _stream_has_json_object(raw: bytes) -> bool:
    """Assemble SSE content deltas and check that the answer is a JSON object."""

    parts: list[str] = []
    for event in _stream_events(raw):
        choices = event.get("choices")
        for choice in choices if isinstance(choices, list) else []:
            content = (choice.get("delta") or {}).get("content")
            if isinstance(content, str):
                parts.append(content)
    # Private reasoning may precede the answer inline; never emit it.
    text = "".join(parts).rsplit("</think>", 1)[-1]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return False
    try:
        return isinstance(json.loads(text[start : end + 1]), dict)
    except json.JSONDecodeError:
        return False


async def _original_streaming_probe(settings: Settings, timeout_seconds: float) -> dict[str, object]:
    """Probe NVIDIA's documented streaming shape without exposing response text."""

    started = time.perf_counter()
    payload = {
        "model": settings.genie_model,
        "messages": [{"role": "user", "content": "Return JSON with one key, ok, set to true."}],
        "temperature": 0,
        "top_p": 1,
        # Reasoning models spend completion tokens before the final answer.
        "max_tokens": 1024,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if settings.genie_model.casefold().startswith("qwen/"):
        payload["chat_template_kwargs"] = {"enable_thinking": True}
    result: dict[str, object] = {
        "payload_shape": "original_streaming",
        "status": "blocked",
        "first_chunk_ms": None,
        "chunks": 0,
        "rate_limit_headers": {},
        "structured_json_valid": False,
    }
    if settings.nvidia_api_key is None:
        result["failure"] = "NVIDIA_API_KEY_NOT_CONFIGURED"
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        return result
    try:
        timeout = httpx.Timeout(timeout_seconds)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async with client.stream(
                "POST",
                f"{settings.genie_api_base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.nvidia_api_key.get_secret_value()}",
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                },
                json=payload,
            ) as response:
                result["http_status"] = response.status_code
                result["rate_limit_headers"] = _safe_headers(response.headers)
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    result["chunks"] = int(result["chunks"]) + 1
                    raw.extend(chunk)
                    if result["first_chunk_ms"] is None:
                        result["first_chunk_ms"] = round((time.perf_counter() - started) * 1000, 2)
                result["usage"] = _stream_usage(bytes(raw))
                result["quota_header_names"] = _quota_header_names(response.headers)
                result["structured_json_valid"] = _stream_has_json_object(bytes(raw))
                result["status"] = "passed" if response.is_success and result["structured_json_valid"] else "blocked"
    except (httpx.HTTPError, httpx.TimeoutException) as exc:
        result["failure"] = type(exc).__name__
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return result


def _delta(after: dict[str, object], before: dict[str, object], name: str) -> int | None:
    """Per-case usage; unknown stays unknown rather than becoming zero."""

    value = after[name]
    return None if value is None else int(value) - int(before[name] or 0)  # type: ignore[call-overload]


def _verdict(sections: dict[str, dict[str, object]]) -> str:
    """Availability and semantics are mandatory; quota is judged on its own evidence."""

    if sections["availability"]["failures"] or sections["semantics"]["failures"] or sections["quota"]["ready"] is False:
        return "blocked"
    return "passed" if sections["quota"]["ready"] is True else "conditional"


async def main() -> None:
    timeout_seconds = max(1.0, min(60.0, float(os.getenv("NVIDIA_DIAGNOSTIC_TIMEOUT_SECONDS", "60"))))
    qualification_model = os.getenv("NVIDIA_QUALIFICATION_MODEL", "nvidia/nemotron-3.5-lightning-30b-a3b")
    settings = Settings(
        genie_provider="openai_compatible",
        genie_model=qualification_model,
        nvidia_model=qualification_model,
        genie_api_base_url="https://integrate.api.nvidia.com/v1",
        genie_provider_max_retries=0,
        genie_provider_max_sleep_seconds=5,
        genie_request_timeout_seconds=timeout_seconds,
    )
    stream_probe = await _original_streaming_probe(settings, timeout_seconds)
    provider = OpenAICompatibleProvider(settings)
    cases: list[dict[str, object]] = []
    smoke_limit = max(1, min(len(QUALIFICATION_CASES), int(os.getenv("NVIDIA_SMOKE_LIMIT", "99"))))
    for case in QUALIFICATION_CASES[:smoke_limit]:
        before = asdict(provider.telemetry)
        started = time.perf_counter()
        try:
            intent = await provider.extract(case.request, {})
            outcome: dict[str, object] = {
                "status": "passed",
                "intent": {name: value for name, value in intent.items() if name != "evidence"},
            }
            failures = check_intent(case.expected, intent)
            outcome["semantic_pass"] = not failures
            outcome["semantic_failures"] = failures
        except ProviderFailure as exc:
            outcome = {"status": "blocked", "failure": exc.telemetry.get("failure_code", "provider_failure")}
        telemetry = asdict(provider.telemetry)
        outcome.update(
            {
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                "request_count": telemetry["request_count"] - before["request_count"],
                "retry_count": telemetry["retry_count"] - before["retry_count"],
                "rate_limit_count": telemetry["rate_limit_count"] - before["rate_limit_count"],
                "input_tokens": _delta(telemetry, before, "input_tokens"),
                "output_tokens": _delta(telemetry, before, "output_tokens"),
                "reasoning_tokens": _delta(telemetry, before, "reasoning_tokens"),
                "last_status": telemetry["last_status"],
                "response_model": telemetry["response_model"],
                "rate_limit_headers": telemetry["rate_limit_headers"],
                "endpoint_host": telemetry["endpoint_host"],
                "validation_error_fields": telemetry["validation_error_fields"],
            }
        )
        cases.append({"name": case.name, "request": case.request, "evidence": outcome})
    availability: list[str] = []
    semantics: list[str] = []
    if stream_probe.get("status") != "passed":
        availability.append("stream_probe_failed")
    for case_result in cases:
        name, evidence = case_result["name"], case_result["evidence"]
        assert isinstance(evidence, dict)
        if evidence["status"] != "passed":
            availability.append(f"{name}: {evidence.get('failure')}")
            continue
        if evidence["response_model"] != qualification_model:
            availability.append(f"{name}: response model identity mismatch")
        if evidence["input_tokens"] is None or evidence["output_tokens"] is None:
            availability.append(f"{name}: token usage unreported")
        semantics.extend(f"{name}: {failure}" for failure in evidence["semantic_failures"])
    if not any(case_result["evidence"]["status"] == "passed" for case_result in cases):  # type: ignore[index]
        semantics.append("no intent was available to check")
    declared_rpm = os.getenv("EVAL_PROVIDER_RPM_LIMIT")
    stream_headers = stream_probe["rate_limit_headers"]
    assert isinstance(stream_headers, dict)
    sections: dict[str, dict[str, object]] = {
        "availability": {"status": "failed" if availability else "passed", "failures": availability},
        "semantics": {"status": "failed" if semantics else "passed", "failures": semantics},
        "quota": quota_readiness(
            {**stream_headers, **provider.telemetry.rate_limit_headers},
            declared_rpm=int(declared_rpm) if declared_rpm else None,
            declared_source=os.getenv("EVAL_PROVIDER_QUOTA_SOURCE"),
        ),
    }
    if provider.telemetry.rate_limit_count:
        sections["quota"] = {**sections["quota"], "ready": False, "observed_429": provider.telemetry.rate_limit_count}
    verdict = _verdict(sections)
    output = {
        "provider": provider.name,
        "endpoint_host": provider.telemetry.endpoint_host,
        "configured_model": provider.model,
        "response_model": provider.telemetry.response_model,
        "diagnostic_timeout_seconds": timeout_seconds,
        "stream_probe": stream_probe,
        "cases": cases,
        "aggregate": {
            name: value
            for name, value in asdict(provider.telemetry).items()
            if name
            in {
                "request_count", "retry_count", "rate_limit_count", "input_tokens", "output_tokens",
                "reasoning_tokens", "usage_unreported_count", "latency_ms",
            }
        },
        "qualification": {"verdict": verdict, **sections},
    }
    print(json.dumps(output, ensure_ascii=False))
    # 0 passed, 2 blocked, 3 only quota evidence is outstanding.
    raise SystemExit({"passed": 0, "blocked": 2, "conditional": 3}[verdict])


if __name__ == "__main__":
    asyncio.run(main())
