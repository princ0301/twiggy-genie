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

from evals.dataset import DEFAULT_ARCHIVE, DatasetBundle, IndependentOracle, IntentRecord, load_dataset
from evals.deterministic import DeterministicProvider
from evals.persistence import inspect_subject
from evals.scenarios import build_plan, evaluate_case
from evals.trace import CaseResult, build_manifest, fingerprint, write_run
from evals.transport import EvaluationHTTPClient, EvaluationSafetyError


def _failure_category(exc: Exception) -> str:
    message = str(exc).lower()
    if "timeout" in message:
        return "timeout"
    if "mcp" in message:
        return "mcp_transport"
    if "chat" in message or "approval" in message:
        return "chat_or_browser"
    if "token" in message or "auth" in message:
        return "authentication"
    return "runner_error"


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


async def _run_live(intent: IntentRecord, oracle: IndependentOracle, args: argparse.Namespace) -> CaseResult:
    started = time.perf_counter()
    expected = oracle.expected_assertions(intent)
    result = CaseResult(intent.id, intent.text, intent.profile, expected)
    browser_subject: str | None = None
    browser_subject_id: str | None = None
    try:
        async with EvaluationHTTPClient(args.base_url, timeout=args.timeout, allow_remote=args.allow_remote) as client:
            token = await client.issue_eval_token(_profile(intent))
            result.subject_fingerprint = fingerprint(token)
            plan = build_plan(intent, oracle)
            constraints = oracle._constraints_from_text(intent)
            await client.mcp_call(
                "search_dishes",
                {
                    "quantity": constraints.get("quantity", 1),
                    "filters": oracle.search_filters(intent),
                },
            )
            cart = await client.mcp_call("view_cart", {})
            cart_before = cart if isinstance(cart, dict) else None
            result.persisted_state["external"] = {"subject": fingerprint(token), "cart_before": cart_before}
            chat_events: list[dict[str, Any]] = []
            approval_sequence: list[dict[str, Any]] = []
            if args.browser:
                await client.signup_browser_user(_profile(intent), case_id=intent.id)
                browser_subject = client.browser_subject
                browser_subject_id = client.browser_subject_id
                cart_before_browser = await client.browser_get("/api/cart")
                conversation_id, events = await client.chat_turn(intent.text, f"p6-case-{intent.id}-first")
                chat_events.extend(events)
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
                    event.get("kind") in {"preview", "cart_preview", "confirmation"} for event in chat_events
                )
                if conversation_id and preview_seen and expected.get("requires_confirmation"):
                    declined = await client.browser_decline(conversation_id)
                    result.persisted_state["decline_branch"] = {"revoked": bool(declined.get("revoked", True))}
                    await client.close_browser_session()
                    await client.signup_browser_user(_profile(intent), case_id=intent.id)
                    browser_subject = client.browser_subject
                    browser_subject_id = client.browser_subject_id
                    cart_before_browser = await client.browser_get("/api/cart")
                    conversation_id, events = await client.chat_turn(intent.text, f"p6-case-{intent.id}-approval")
                    chat_events = list(events)
                    if plan.clarification_reply and conversation_id:
                        conversation_id, followup = await client.chat_turn(
                            plan.clarification_reply, f"p6-case-{intent.id}-approval-clarify", conversation_id
                        )
                        chat_events.extend(followup)
                    if plan.edit_reply and conversation_id:
                        conversation_id, edit_events = await client.chat_turn(
                            plan.edit_reply, f"p6-case-{intent.id}-approval-edit", conversation_id
                        )
                        chat_events.extend(edit_events)
                if conversation_id:
                    result.persisted_state["conversation_id"] = fingerprint(conversation_id)
                    preview_seen = any(
                        event.get("kind") in {"preview", "cart_preview", "confirmation"} for event in chat_events
                    )
                    if preview_seen and expected.get("requires_confirmation"):
                        approval = await client.browser_approve(conversation_id, stage="normal")
                        approval_sequence.append({"stage": "normal", "subject": browser_subject, "nonce_bound": True})
                        if approval.get("requires_high"):
                            approval = await client.browser_approve(conversation_id, stage="high")
                            approval_sequence.append({"stage": "high", "subject": browser_subject, "nonce_bound": True})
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
                await client.close_browser_session()
            external_after = await client.mcp_call("view_cart", {})
            result.persisted_state["external"]["cart_after"] = external_after
            result.trace = client.trace.events
            result.tool_calls = client.tool_calls
            result.retries = client.retries
            result.first_token_ms = client.first_token_ms
            usage = next(
                (
                    event.get("data", {}).get("usage") or event.get("data", {})
                    for event in chat_events
                    if isinstance(event.get("data"), dict)
                    and (isinstance(event["data"].get("usage"), dict) or "input_tokens" in event["data"])
                ),
                None,
            )
            if isinstance(usage, dict):
                result.token_usage = {
                    "input": usage.get("input_tokens", usage.get("prompt_tokens")),
                    "output": usage.get("output_tokens", usage.get("completion_tokens")),
                    "cached": usage.get("cached_tokens"),
                    "other": usage.get("other_tokens"),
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
            order_snapshot = (
                {"subject": browser_subject, "orders": (persisted or {}).get("orders", [])} if persisted else None
            )
            passed, assertions = evaluate_case(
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
            )
            result.assertions.extend([assertion.__dict__ for assertion in assertions])
            result.raw_pass = passed
            result.feasibility_aware_pass = passed and (
                expected.get("feasible_count", 0) > 0
                or expected.get("refuse_or_alternative")
                or expected.get("requires_clarification")
            )
            result.status = "passed" if passed else "failed"
            if not passed:
                result.failure_category = "no_agent_execution" if not browser_subject else "oracle_assertion"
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
    return result


async def run(args: argparse.Namespace) -> list[CaseResult]:
    dataset: DatasetBundle = load_dataset(args.dataset)
    oracle = IndependentOracle(dataset)
    records = list(dataset.intents) if args.all else list(dataset.intents[: args.limit])
    rng = random.Random(args.seed)
    rng.shuffle(records)
    if args.deterministic:
        return [await _run_deterministic(intent, oracle) for intent in records]
    if not args.base_url:
        raise EvaluationSafetyError("--base-url is required unless --deterministic is used")
    async with EvaluationHTTPClient(args.base_url, timeout=args.timeout, allow_remote=args.allow_remote) as client:
        await client.verify_isolated_environment(args.database_url, allow_remote=args.allow_remote)
    return [await _run_live(intent, oracle, args) for intent in records]


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("--dataset", type=Path, default=DEFAULT_ARCHIVE)
    command.add_argument("--base-url", help="isolated evaluation deployment URL")
    command.add_argument("--output-dir", type=Path, default=Path("artifacts/evals"))
    command.add_argument("--seed", type=int, default=42)
    command.add_argument("--limit", type=int, default=40)
    command.add_argument("--all", action="store_true", help="schedule all 40 source intents")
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
    command.add_argument("--timeout", type=float, default=45.0)
    command.add_argument(
        "--database-url", default=os.getenv("EVAL_DATABASE_URL"), help="read-only isolated PostgreSQL URL"
    )
    command.add_argument("--model", default=os.getenv("GENIE_MODEL"))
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
    results = asyncio.run(run(args))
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
