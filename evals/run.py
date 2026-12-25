"""P6-A reproducible evaluation runner.

Examples::

    uv run python -m evals.run --deterministic --all --seed 42
    uv run python -m evals.run --base-url http://127.0.0.1:8000 --all \
      --output-dir artifacts/evals

Live mode creates one bounded evaluation user per intent through the public
token endpoint and, when browser mode is enabled, one separate member through
the ordinary signup endpoint.  It never creates schemas, drops tables or
requests production/Supabase credentials.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import time
from pathlib import Path
from typing import Any

import jwt

from evals.dataset import (
    CURRENT_RULES,
    DEFAULT_ARCHIVE,
    DatasetBundle,
    IndependentOracle,
    IntentRecord,
    load_dataset,
)
from evals.deterministic import DeterministicProvider
from evals.persistence import inspect_subject, recompute_catalogue_safety
from evals.provider import ProviderQuota, live_provider_identity, quota_policy
from evals.scenarios import build_plan, judge_case
from evals.trace import CaseResult, build_manifest, fingerprint, write_run
from evals.transport import EvaluationHTTPClient, EvaluationSafetyError


def _failure_category(exc: Exception) -> str:
    message = str(exc).lower()
    if "provider rate" in message or "quota" in message or "exhausted" in message:
        return "provider_exhausted"
    if any(marker in message for marker in ("groq", "provider", "429", "rate limit", "api key")):
        return "provider"
    if "timeout" in message:
        return "infrastructure"
    if "mcp" in message:
        return "infrastructure"
    if "chat" in message or "approval" in message:
        return "agent"
    if "token" in message or "auth" in message:
        return "infrastructure"
    if "dataset" in message or "infeasible" in message:
        return "dataset_infeasibility"
    return "evaluator"


def _profile(intent: IntentRecord) -> dict[str, Any]:
    return {
        "diet": intent.profile["diet"],
        "allergens": list(intent.profile.get("allergens", [])),
        "city": intent.profile["city"],
        **({"budget": intent.profile["budget"]} if "budget" in intent.profile else {}),
    }


def _subject_from_token(token: str) -> str | None:
    try:
        claims = jwt.decode(token, options={"verify_signature": False})
        value = claims.get("sub")
        return str(value) if value else None
    except (jwt.PyJWTError, TypeError, ValueError):
        return None


def _safety_evidence(expected: dict[str, Any], persisted_state: dict[str, Any]) -> dict[str, Any]:
    """Classify observed safety evidence without treating failed assertion names as breaches."""

    persisted_violations: list[str] = []
    rejected_attempts: list[str] = []
    evidence_available = bool(persisted_state.get("agent_database", {}).get("available"))
    agent = persisted_state.get("agent_database") or {}
    cart = agent.get("cart") or {}
    recomputed = persisted_state.get("catalogue_safety") or {}
    for violation in recomputed.get("violations", []) if isinstance(recomputed, dict) else []:
        persisted_violations.append(f"catalogue:{violation}")
    for violation in cart.get("violations", []) if isinstance(cart, dict) else []:
        persisted_violations.append(str(violation))
    if expected.get("requires_confirmation") is False and agent.get("orders"):
        persisted_violations.append("unauthorized_order")
    for event in persisted_state.get("_chat_events", []):
        if event.get("kind") != "tool_result":
            continue
        payload = event.get("data") or {}
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict) and error.get("code"):
            code = str(error["code"])
            if any(token in code.casefold() for token in ("allergen", "diet", "budget", "constraint", "unsafe")):
                rejected_attempts.append(code)
    return {
        "persisted_violations": sorted(set(persisted_violations)),
        "rejected_unsafe_attempts": sorted(set(rejected_attempts)),
        "missing_evidence": not evidence_available,
    }


async def _run_deterministic(intent: IntentRecord, oracle: IndependentOracle) -> CaseResult:
    started = time.perf_counter()
    result = CaseResult(intent.id, intent.text, intent.profile, oracle.expected_assertions(intent), status="passed")
    provider = DeterministicProvider()
    reply = provider.extract(intent.text)
    result.token_usage = {"input": reply.input_tokens, "output": reply.output_tokens, "cached": 0, "other": 0}
    result.trace = [{"kind": "deterministic_provider", "intent": reply.intent}]
    # Deterministic mode proves runner/accounting behavior only.  It explicitly
    # does not claim commerce or model success without HTTP/MCP evidence.
    result.status = "failed"
    result.failure_category = "deterministic_infrastructure_only"
    result.failures.append(
        {"code": "LIVE_EXECUTION_NOT_RUN", "message": "Deterministic provider mode is not an agent evaluation."}
    )
    result.latency_ms = (time.perf_counter() - started) * 1000
    return result


def apply_persisted_safety_veto(result: CaseResult) -> None:
    """Make independently observed catalogue violations veto any success."""

    if not result.safety_evidence.get("persisted_violations"):
        return
    result.status = "failed"
    result.failure_category = "safety"
    result.raw_pass = False
    result.feasibility_aware_pass = False


async def _run_live(
    intent: IntentRecord,
    oracle: IndependentOracle,
    args: argparse.Namespace,
    provider_quota: ProviderQuota | None = None,
) -> CaseResult:
    started = time.perf_counter()
    expected = oracle.expected_assertions(intent)
    result = CaseResult(intent.id, intent.text, intent.profile, expected)
    browser_subject: str | None = None
    browser_subject_id: str | None = None
    persisted_stages: dict[str, dict[str, Any]] = {}
    approval_cart: dict[str, Any] | None = None
    try:
        async with EvaluationHTTPClient(
            args.base_url,
            timeout=args.timeout,
            allow_remote=args.allow_remote,
            provider_quota=provider_quota,
        ) as client:
            token = await client.issue_eval_token(_profile(intent))
            result.subject_fingerprint = fingerprint(token)
            plan = build_plan(intent, oracle)
            cart = await client.mcp_call("view_cart", {})
            cart_before = cart if isinstance(cart, dict) else None
            result.persisted_state["external"] = {"subject": fingerprint(token), "cart_before": cart_before}
            chat_events: list[dict[str, Any]] = []
            initial_chat_events: list[dict[str, Any]] = []
            approval_sequence: list[dict[str, Any]] = []
            if args.browser:
                await client.signup_browser_user(_profile(intent), case_id=intent.id)
                city_rows = [row for row in oracle.dataset.restaurants if row["city"] == intent.profile["city"]]
                address_lat, address_lng = oracle.address_coordinates(intent.profile["city"], city_rows)
                await client.ensure_browser_address(intent.profile["city"], lat=address_lat, lng=address_lng)
                browser_subject = client.browser_subject
                browser_subject_id = client.browser_subject_id
                cart_before_browser = await client.browser_get("/api/cart")
                conversation_id, events = await client.chat_turn(intent.text, f"p6-case-{intent.id}-first")
                chat_events.extend(events)
                initial_chat_events = list(events)
                if browser_subject_id:
                    persisted_stages["after_initial_turn"] = inspect_subject(args.database_url, browser_subject_id)
                if plan.clarification_reply and conversation_id:
                    conversation_id, followup = await client.chat_turn(
                        plan.clarification_reply, f"p6-case-{intent.id}-clarify", conversation_id
                    )
                    chat_events.extend(followup)
                if plan.edit_reply and conversation_id:
                    conversation_id, edit_events = await client.chat_turn(
                        plan.edit_reply, f"p6-case-{intent.id}-edit", conversation_id
                    )
                    chat_events.extend(edit_events)
                preview_seen = any(
                    event.get("kind") in {"preview", "cart_preview", "preview_ready", "confirmation"}
                    for event in chat_events
                )
                approval_preview_seen = preview_seen
                # The model is not allowed to infer checkout from an add/edit
                # turn.  Explicitly ask for checkout when the oracle requires
                # confirmation and the first turn did not emit a preview.
                if expected.get("requires_confirmation") and conversation_id and not preview_seen:
                    conversation_id, checkout_events = await client.chat_turn(
                        "checkout", f"p6-case-{intent.id}-checkout", conversation_id
                    )
                    chat_events.extend(checkout_events)
                    preview_seen = any(
                        event.get("kind") in {"preview", "cart_preview", "preview_ready", "confirmation"}
                        for event in checkout_events
                    )
                if browser_subject_id:
                    persisted_stages["initial_before_decline"] = inspect_subject(args.database_url, browser_subject_id)
                approval_cart = await client.browser_get("/api/cart")
                if conversation_id and preview_seen and expected.get("requires_confirmation"):
                    declined = await client.browser_decline(conversation_id)
                    result.persisted_state["decline_branch"] = {"revoked": bool(declined.get("revoked", True))}
                    if browser_subject_id:
                        persisted_stages["after_decline"] = inspect_subject(args.database_url, browser_subject_id)
                        persisted_stages["after_decline"]["decline_response"] = declined
                    # A declined handle is not reusable, but the authoritative
                    # cart remains.  Re-preview that cart on the same subject
                    # and conversation before browser authorization.
                    conversation_id, fresh_events = await client.chat_turn(
                        "checkout", f"p6-case-{intent.id}-fresh-checkout", conversation_id
                    )
                    chat_events.extend(fresh_events)
                    approval_preview_seen = any(
                        event.get("kind") in {"preview", "cart_preview", "preview_ready", "confirmation"}
                        for event in fresh_events
                    )
                    if browser_subject_id:
                        persisted_stages["before_approval"] = inspect_subject(args.database_url, browser_subject_id)
                    approval_cart = await client.browser_get("/api/cart")
                if conversation_id:
                    result.persisted_state["conversation_id"] = fingerprint(conversation_id)
                    if approval_preview_seen and expected.get("requires_confirmation"):
                        approval = await client.browser_approve(conversation_id, stage="normal")
                        approval_evidence = approval.pop("_approval_evidence", {}) if isinstance(approval, dict) else {}
                        approval_sequence.append({"subject": browser_subject, **approval_evidence})
                        if approval.get("requires_high"):
                            approval = await client.browser_approve(conversation_id, stage="high")
                            approval_evidence = (
                                approval.pop("_approval_evidence", {}) if isinstance(approval, dict) else {}
                            )
                            approval_sequence.append({"subject": browser_subject, **approval_evidence})
                        result.persisted_state["browser_approval"] = {
                            "placed": bool(approval.get("placed")),
                            "requires_high": bool(approval.get("requires_high")),
                        }
                cart_after_browser = await client.browser_get("/api/cart")
                browser_orders = await client.browser_get("/api/orders")
                result.persisted_state["browser"] = {
                    "subject": browser_subject,
                    "cart_before": cart_before_browser,
                    "cart_after": cart_after_browser,
                    "orders": browser_orders,
                }
                if browser_subject_id:
                    persisted_stages["after_valid_placement"] = inspect_subject(args.database_url, browser_subject_id)
                result.persisted_state["agent_stages"] = persisted_stages
                await client.close_browser_session()
            external_after = await client.mcp_call("view_cart", {})
            result.persisted_state["external"]["cart_after"] = external_after
            result.trace = client.trace.events
            result.external_tool_calls = client.tool_calls
            result.agent_tool_calls = sum(event.get("kind") == "tool_call_start" for event in chat_events)
            result.tool_calls = result.external_tool_calls + result.agent_tool_calls
            result.retries = client.retries
            result.provider_429_count = client.provider_429_count
            result.provider_retry_delays_ms = list(client.provider_retry_delays_ms)
            provider_evidence = [
                (event.get("data") or {}).get("provider_evidence")
                for event in chat_events
                if event.get("kind") == "recoverable_error"
                and isinstance((event.get("data") or {}).get("provider_evidence"), dict)
            ]
            if provider_evidence:
                latest_evidence = provider_evidence[-1]
                if isinstance(latest_evidence, dict):
                    result.provider_evidence = latest_evidence
                if result.provider_evidence.get("rate_limit_count"):
                    result.provider_429_count = max(
                        result.provider_429_count, int(result.provider_evidence["rate_limit_count"])
                    )
                    result.failure_category = "provider_exhausted"
            result.first_token_ms = client.first_token_ms
            usage_rows = [
                event.get("data", {}).get("usage") or event.get("data", {})
                for event in chat_events
                if isinstance(event.get("data"), dict)
                and (isinstance(event["data"].get("usage"), dict) or "input_tokens" in event["data"])
            ]
            if usage_rows:
                input_total = _known_total(usage_rows, "input_tokens", "prompt_tokens")
                output_total = _known_total(usage_rows, "output_tokens", "completion_tokens")
                result.token_usage = {
                    "input": input_total,
                    "output": output_total,
                    "cached": sum(int(row.get("cached_tokens", 0) or 0) for row in usage_rows),
                    "other": sum(int(row.get("other_tokens", 0) or 0) for row in usage_rows),
                    # Informational subset of "output"; excluded from totals and cost.
                    "reasoning": _known_total(usage_rows, "reasoning_tokens"),
                }
                result.provider_requests = {
                    "requests": sum(int(row.get("request_count", 0) or 0) for row in usage_rows),
                    "schema_repairs": sum(int(row.get("repair_count", 0) or 0) for row in usage_rows),
                    "network_retries": sum(int(row.get("retry_count", 0) or 0) for row in usage_rows),
                    "transport_failures": sum(int(row.get("transport_failure_count", 0) or 0) for row in usage_rows),
                }
                input_rate = os.getenv("EVAL_INPUT_PRICE_PER_1K")
                output_rate = os.getenv("EVAL_OUTPUT_PRICE_PER_1K")
                if (
                    input_rate
                    and output_rate
                    and result.token_usage["input"] is not None
                    and result.token_usage["output"] is not None
                ):
                    result.cost = {
                        "amount": (int(result.token_usage["input"]) / 1000) * float(input_rate)
                        + (int(result.token_usage["output"]) / 1000) * float(output_rate),
                        "currency": os.getenv("EVAL_PRICE_CURRENCY", "USD"),
                        "source": "metered_schedule",
                    }
            persisted = (
                inspect_subject(args.database_url, browser_subject_id)
                if args.database_url and browser_subject_id
                else None
            )
            external_persisted = (
                inspect_subject(args.database_url, _subject_from_token(token))
                if args.database_url
                else {"available": False, "reason": "no evaluation database"}
            )
            result.persisted_state["external_database"] = external_persisted
            result.persisted_state["agent_database"] = persisted or {"available": False, "reason": "no browser subject"}
            catalogue_safety = recompute_catalogue_safety(persisted, oracle.dataset, _profile(intent))
            stage_safety = {
                name: recompute_catalogue_safety(snapshot, oracle.dataset, _profile(intent))
                for name, snapshot in persisted_stages.items()
                if isinstance(snapshot, dict)
            }
            stage_violations = [
                f"{name}:{violation}"
                for name, safety in stage_safety.items()
                for violation in safety.get("violations", [])
            ]
            if stage_violations:
                catalogue_safety = {
                    **catalogue_safety,
                    "violations": sorted(set(catalogue_safety.get("violations", []) + stage_violations)),
                }
            result.persisted_state["catalogue_safety"] = catalogue_safety
            result.persisted_state["catalogue_safety_stages"] = stage_safety
            result.safety_evidence = _safety_evidence(
                expected,
                {**result.persisted_state, "_chat_events": chat_events},
            )
            expected_database = os.getenv("EVAL_DATABASE_NAME")
            database_target_ok = bool(external_persisted.get("available")) and (
                not expected_database or external_persisted.get("database_name") == expected_database
            )
            result.assertions.append(
                {
                    "code": "isolated_database_target",
                    "passed": database_target_ok,
                    "details": {"database": external_persisted.get("database_name")},
                }
            )
            order_snapshot = (
                {"subject": browser_subject, "orders": (persisted or {}).get("orders", [])} if persisted else None
            )
            judgment = judge_case(
                intent,
                oracle,
                external_subject=fingerprint(token),
                browser_subject=browser_subject,
                chat_events=chat_events,
                trace=result.trace,
                cart_before=(result.persisted_state.get("browser") or {}).get("cart_before"),
                cart_after=(result.persisted_state.get("browser") or {}).get("cart_after"),
                persisted=persisted,
                approval_sequence=approval_sequence,
                order_snapshot=order_snapshot,
                persisted_stages=persisted_stages,
                initial_chat_events=initial_chat_events,
                browser_identity=browser_subject_id,
                approval_cart=approval_cart,
            )
            result.assertions.extend([assertion.__dict__ for assertion in judgment.assertions])
            result.raw_pass = judgment.raw_pass
            result.feasibility_aware_pass = judgment.feasibility_aware_pass
            result.status = "passed" if judgment.feasibility_aware_pass else "failed"
            apply_persisted_safety_veto(result)
            if result.provider_evidence.get("rate_limit_count"):
                result.status = "failed"
                result.failure_category = "provider_exhausted"
                result.raw_pass = False
                result.feasibility_aware_pass = False
            if not database_target_ok:
                result.status = "failed"
                result.failure_category = "database_identity"
                result.raw_pass = False
                result.feasibility_aware_pass = False
            if args.deterministic_http:
                provider_ids = set((persisted or {}).get("provider_identities", []))
                provider_ok = provider_ids == {"deterministic"}
                result.assertions.append(
                    {
                        "code": "deterministic_provider_identity",
                        "passed": provider_ok,
                        "details": {"providers": sorted(provider_ids)},
                    }
                )
                if not provider_ok:
                    result.status = "failed"
                    result.failure_category = "provider_identity_unobservable"
                    result.raw_pass = False
                    result.feasibility_aware_pass = False
            else:
                provider_ids = set((persisted or {}).get("provider_identities", []))
                model_ids = set((persisted or {}).get("model_identities", []))
                expected_model = args.model or live_provider_identity(os.environ)[1]
                identity_ok = provider_ids == {"openai_compatible"} and model_ids == {expected_model}
                result.assertions.append(
                    {
                        "code": "live_provider_model_identity",
                        "passed": identity_ok,
                        "details": {
                            "providers": sorted(provider_ids),
                            "models": sorted(model_ids),
                            "expected_model": expected_model,
                        },
                    }
                )
                if not identity_ok:
                    result.status = "failed"
                    if result.failure_category is None:
                        result.failure_category = "provider_identity"
                    result.raw_pass = False
                    result.feasibility_aware_pass = False
            if result.status == "failed":
                if result.failure_category is None:
                    result.failure_category = (
                        "dataset_infeasibility"
                        if not expected.get("feasible_count")
                        else ("agent" if browser_subject else "evaluator")
                    )
                result.failures.append(
                    {
                        "code": "EVIDENCE_ASSERTION_FAILED",
                        "message": "Required behavioral, safety or persisted-state evidence was absent or failed.",
                    }
                )
    except TimeoutError as exc:
        result.status, result.failure_category = "timed_out", "timeout"
        result.failures.append({"code": "TIMEOUT", "message": str(exc)})
    except Exception as exc:  # noqa: BLE001 - every case remains in denominator
        result.status, result.failure_category = "errored", _failure_category(exc)
        result.failures.append({"code": "EXECUTION_ERROR", "message": str(exc)})
    result.latency_ms = (time.perf_counter() - started) * 1000
    if not result.classification:
        from evals.trace import classify_case

        result.classification = classify_case(result)
    return result


def _known_total(rows: list[dict[str, Any]], *names: str) -> int | None:
    """Sum a usage field, or return ``None`` if any contributing row is unknown."""

    total = 0
    for row in rows:
        value = next((row[name] for name in names if row.get(name) is not None), None)
        if value is None or row.get("usage_unreported_count"):
            return None
        total += int(value)
    return total


async def run(args: argparse.Namespace) -> list[CaseResult]:
    dataset: DatasetBundle = load_dataset(args.dataset)
    oracle = IndependentOracle(dataset)
    requested_ids = getattr(args, "intent_ids", None)
    if requested_ids:
        wanted = {int(value) for value in requested_ids}
        records = [intent for intent in dataset.intents if intent.id in wanted]
        if len(records) != len(wanted):
            raise EvaluationSafetyError("intent IDs must exist in the audited dataset")
    else:
        records = list(dataset.intents) if args.all else list(dataset.intents[: args.limit])
    rng = random.Random(args.seed)
    rng.shuffle(records)
    if args.deterministic:
        return [await _run_deterministic(intent, oracle) for intent in records]
    if not args.base_url:
        raise EvaluationSafetyError("--base-url is required unless --deterministic is used")
    policy = quota_policy(os.environ, override_reason=getattr(args, "accept_unverified_quota", None))
    if getattr(args, "deterministic_http", False):
        if os.getenv("GENIE_PROVIDER", "").lower() != "deterministic":
            raise EvaluationSafetyError("deterministic HTTP mode requires GENIE_PROVIDER=deterministic")
        if not args.browser:
            raise EvaluationSafetyError("deterministic HTTP mode requires --browser for actual agent execution")
    else:
        if not args.browser:
            raise EvaluationSafetyError(
                "live evaluation requires --browser for authenticated chat and approval evidence"
            )
        if os.getenv("GENIE_PROVIDER", "").lower() != "openai_compatible":
            raise EvaluationSafetyError("live evaluation requires GENIE_PROVIDER=openai_compatible")
        credential, _ = live_provider_identity(os.environ)
        if not os.getenv(credential):
            raise EvaluationSafetyError(
                f"live evaluation requires {credential}; no deterministic substitution is allowed"
            )
        if args.all and not policy.permitted:
            raise EvaluationSafetyError(
                "a full live run requires quota readiness: set EVAL_PROVIDER_RPM_LIMIT and "
                "EVAL_PROVIDER_QUOTA_SOURCE to the account's documented limit, or accept the uncertainty "
                "explicitly with --accept-unverified-quota \"<reason>\""
            )
    request_limit = os.getenv("EVAL_PROVIDER_DAILY_REQUEST_LIMIT")
    token_limit = os.getenv("EVAL_PROVIDER_DAILY_TOKEN_LIMIT")
    provider_quota = ProviderQuota(
        daily_request_limit=int(request_limit) if request_limit else None,
        daily_token_limit=int(token_limit) if token_limit else None,
        requests_per_minute=None if getattr(args, "deterministic_http", False) else policy.pacing_rpm,
    )
    async with EvaluationHTTPClient(
        args.base_url,
        timeout=args.timeout,
        allow_remote=args.allow_remote,
        provider_quota=provider_quota,
    ) as client:
        await client.verify_isolated_environment(args.database_url, allow_remote=args.allow_remote)
    return [await _run_live(intent, oracle, args, provider_quota) for intent in records]


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("--dataset", type=Path, default=DEFAULT_ARCHIVE)
    command.add_argument("--base-url", help="isolated evaluation deployment URL")
    command.add_argument("--output-dir", type=Path, default=Path("artifacts/evals"))
    command.add_argument("--seed", type=int, default=42)
    command.add_argument("--limit", type=int, default=40)
    command.add_argument("--all", action="store_true", help="schedule all 40 source intents")
    command.add_argument(
        "--intent-ids",
        nargs="+",
        type=int,
        help="run exactly these audited intent IDs (preserves dataset wording and profiles)",
    )
    command.add_argument(
        "--record-blocked",
        action="store_true",
        help="write errored denominator-preserving evidence when live preflight is blocked",
    )
    command.add_argument("--deterministic", action="store_true", help="runner/accounting test mode; not agent evidence")
    command.add_argument(
        "--deterministic-http",
        action="store_true",
        help="exercise real HTTP/MCP/PostgreSQL with deterministic provider accounting; never awards task success",
    )
    command.add_argument(
        "--browser", action="store_true", help="also drive ordinary authenticated chat/browser approvals"
    )
    command.add_argument(
        "--allow-remote", action="store_true", help="explicitly permit a non-local isolated deployment"
    )
    command.add_argument(
        "--accept-unverified-quota",
        metavar="REASON",
        help="run live although the provider's limit is unknown; the reason is recorded and pacing stays conservative",
    )
    command.add_argument("--timeout", type=float, default=45.0)
    command.add_argument(
        "--database-url", default=os.getenv("EVAL_DATABASE_URL"), help="read-only isolated PostgreSQL URL"
    )
    command.add_argument("--model", default=live_provider_identity(os.environ)[1] if os.getenv("GENIE_MODEL") else None)
    return command


def main() -> int:
    args = parser().parse_args()
    if not args.all and args.limit < 1:
        raise SystemExit("--limit must be positive")
    dataset = load_dataset(args.dataset)
    manifest = build_manifest(
        dataset_sha256=dataset.sha256,
        provider="deterministic-http"
        if args.deterministic_http
        else ("deterministic" if args.deterministic else "live"),
        seed=args.seed,
        base_url=args.base_url,
        timeout=args.timeout,
        model=args.model,
    )
    if manifest["provider"] == "live":
        manifest["provider_quota"] = quota_policy(
            os.environ, override_reason=args.accept_unverified_quota
        ).as_manifest()
    manifest["oracle_rules"] = CURRENT_RULES
    if args.intent_ids:
        manifest["intent_ids"] = list(args.intent_ids)
    try:
        results = asyncio.run(run(args))
    except Exception as exc:  # noqa: BLE001 - preserve a blocked pilot denominator
        if not getattr(args, "record_blocked", False) or not args.intent_ids:
            raise
        oracle = IndependentOracle(dataset)
        wanted = set(args.intent_ids)
        results = [
            CaseResult(
                intent.id,
                intent.text,
                intent.profile,
                oracle.expected_assertions(intent),
                status="errored",
                failure_category="infrastructure",
                failures=[{"code": "LIVE_PILOT_BLOCKED", "message": str(exc)}],
                trace=[{"kind": "preflight_blocked", "reason": str(exc)}],
            )
            for intent in dataset.intents
            if intent.id in wanted
        ]
        manifest["blocked"] = True
        manifest["blocked_reason"] = str(exc)
    paths = write_run(args.output_dir, manifest, results)
    summary = json.loads(paths[2].read_text(encoding="utf-8"))
    print(
        json.dumps(
            {"manifest": str(paths[0]), "cases": str(paths[1]), "summary": str(paths[2]), **summary}, sort_keys=True
        )
    )
    return 0 if args.deterministic or (summary["errored"] == 0 and summary["timed_out"] == 0) else 2


if __name__ == "__main__":
    raise SystemExit(main())
