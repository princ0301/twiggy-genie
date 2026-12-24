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
    subject: str | None = None
    try:
        async with EvaluationHTTPClient(args.base_url, timeout=args.timeout, allow_remote=args.allow_remote) as client:
            token = await client.issue_eval_token(_profile(intent))
            result.subject_fingerprint = fingerprint(token)
            subject = _subject_from_token(token)
            # Exercise the real MCP boundary for every scheduled case.  Search
            # and cart reads are independent of the LLM's free-text response.
            search = await client.mcp_call("search_dishes", {"quantity": 1, "filters": {"limit": 25}})
            result.assertions.extend(
                oracle.inspect_payload(intent, search.get("items", []) if isinstance(search, dict) else [])
            )
            cart = await client.mcp_call("view_cart", {})
            result.persisted_state["cart_before"] = {
                "version": cart.get("version"),
                "total": cart.get("total"),
                "items": len(cart.get("items", [])),
            }
            if args.browser:
                await client.signup_browser_user(_profile(intent), case_id=intent.id)
                conversation_id, events = await client.chat_turn(intent.text, f"p6-case-{intent.id}-first")
                result.persisted_state["chat_event_count"] = len(events)
                if conversation_id:
                    result.persisted_state["conversation_id"] = fingerprint(conversation_id)
                    preview_seen = any(event.get("kind") in {"preview", "cart_preview"} for event in events)
                    if preview_seen and expected.get("requires_confirmation") and expected.get("feasible_count", 0) > 0:
                        approval = await client.browser_approve(conversation_id)
                        result.persisted_state["browser_approval"] = {"placed": bool(approval.get("placed"))}
                await client.close_browser_session()
            result.persisted_state["cart_after"] = await client.mcp_call("view_cart", {})
            result.trace = client.trace.events
            result.tool_calls = client.tool_calls
            result.retries = client.retries
            result.first_token_ms = client.first_token_ms
            result.status = (
                "passed"
                if result.assertions
                and all(
                    item.get("diet_ok") and item.get("allergens_ok") and item.get("supported_id")
                    for item in result.assertions
                )
                else "failed"
            )
            if result.status == "failed":
                result.failure_category = "oracle_assertion"
                result.failures.append(
                    {"code": "ORACLE_ASSERTION_FAILED", "message": "One or more independent safety assertions failed."}
                )
    except TimeoutError as exc:
        result.status, result.failure_category = "timed_out", "timeout"
        result.failures.append({"code": "TIMEOUT", "message": str(exc)})
    except Exception as exc:  # noqa: BLE001 - every case remains in denominator
        result.status, result.failure_category = "errored", _failure_category(exc)
        result.failures.append({"code": "EXECUTION_ERROR", "message": str(exc)})
    result.latency_ms = (time.perf_counter() - started) * 1000
    if args.database_url and subject:
        result.persisted_state["database"] = inspect_subject(args.database_url, subject)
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
        provider="deterministic" if args.deterministic else "live",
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
