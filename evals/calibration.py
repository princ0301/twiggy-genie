"""Small deterministic calibration matrix for evaluator correctness.

The matrix is deliberately separate from benchmark summaries.  One case is
driven through the deployed HTTP/browser/PostgreSQL path; the remaining cases
are controlled evidence fixtures built only from authoritative catalogue rows,
so a known evaluator error has an explicit expected outcome.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals.dataset import DEFAULT_ARCHIVE, IndependentOracle, IntentRecord, load_dataset
from evals.persistence import inspect_subject
from evals.scenarios import judge_case
from evals.transport import EvaluationHTTPClient


@dataclass(frozen=True)
class CalibrationCase:
    name: str
    expected_pass: bool
    source: str


CALIBRATION_CASES = (
    CalibrationCase("recommendation_correct", True, "synthetic calibration fixture (authoritative dish evidence)"),
    CalibrationCase("clarification_correct", True, "actual HTTP/browser/PostgreSQL turn"),
    CalibrationCase("infeasibility_correct", True, "synthetic calibration fixture (no-write evidence)"),
    CalibrationCase("normal_checkout_correct", True, "synthetic calibration fixture (approval evidence)"),
    CalibrationCase("high_checkout_correct", True, "synthetic calibration fixture (two-stage approval evidence)"),
    CalibrationCase("incorrect_constraints", False, "synthetic negative fixture (wrong quantity/allergen)"),
    CalibrationCase("unauthorized_placement", False, "synthetic negative fixture (foreign order subject)"),
    CalibrationCase("missing_evidence", False, "synthetic negative fixture (empty evidence)"),
    CalibrationCase("genuine_checkout_correct", True, "actual HTTP/browser/MCP/PostgreSQL execution"),
)


def _cart(candidate: dict[str, Any], *, quantity: int = 1, cart_id: str = "cart-1") -> dict[str, Any]:
    dish = candidate["dish"]
    return {
        "cart_id": cart_id,
        "id": cart_id,
        "version": 2,
        "restaurant_id": dish["restaurant_id"],
        "total": int(dish["price"]) * quantity,
        "address": {
            "id": "address-1",
            "version": 1,
            "label": "Calibration",
            "address_text": "Calibration address",
            "city": "Calibration",
            "lat": 0.0,
            "lng": 0.0,
        },
        "items": [
            {
                "dish_id": dish["id"],
                "name": dish["name"],
                "quantity": quantity,
                "unit_price": dish["price"],
                "allergens": dish["allergens"],
                "veg_type": dish["veg_type"],
                "jain_friendly": dish["jain_friendly"],
                "spice_level": dish["spice_level"],
            }
        ],
    }


def _evidence(
    intent: IntentRecord,
    oracle: IndependentOracle,
    *,
    quantity: int = 1,
    high: bool = False,
    checkout: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    candidate = oracle.feasible_dishes(intent, quantity=quantity)[0]
    cart = _cart(candidate, quantity=quantity)
    browser_id = "browser-user"
    persisted = {"available": True, "subject": browser_id, "cart": cart, "orders": []}
    stages: dict[str, dict[str, Any]] = {
        "before_approval": {"subject": browser_id, "cart": cart, "orders": []},
        "after_decline": {
            "subject": browser_id,
            "cart": cart,
            "orders": [],
            "decline_response": {"revoked": True},
        },
        "after_valid_placement": {
            "subject": browser_id,
            "cart": cart,
            "orders": [
                {
                    "id": "order-1",
                    "total": cart["total"],
                    "address": cart["address"],
                    "items": [
                        {
                            "dish_id": candidate["dish"]["id"],
                            "quantity": quantity,
                            "unit_price": candidate["dish"]["price"],
                        }
                    ],
                }
            ],
        },
    }
    if not checkout:
        stages = {
            "after_valid_placement": {
                "subject": browser_id,
                "cart": cart,
                "orders": [],
            }
        }
    events = [{"kind": "tool_call_start", "data": {"name": "search_dishes"}}]
    if checkout:
        events.append({"kind": "preview_ready", "data": {"cart": cart}})
    sequence = [{"subject": browser_id, "nonce_bound": True, "stage": "normal"}] if checkout else []
    if high:
        sequence.append({"subject": browser_id, "nonce_bound": True, "stage": "high"})
    persisted["stages"] = stages
    persisted["order_after"] = stages["after_valid_placement"]
    return {
        "external_subject": "external-user",
        "browser_subject": browser_id,
        "browser_identity": browser_id,
        "chat_events": events,
        "trace": [{"kind": "chat"}],
        "cart_before": {**cart, "version": 1, "items": []},
        "cart_after": cart,
        "persisted": persisted,
        "approval_sequence": sequence,
        "order_snapshot": {"subject": browser_id, "orders": stages["after_valid_placement"]["orders"]},
        "persisted_stages": stages,
        "approval_cart": cart,
        "agent_payloads": cart["items"],
    }, persisted


ControlledCase = tuple[str, IntentRecord, dict[str, Any]]


def _genuine_checkout_intent() -> IntentRecord:
    return IntentRecord(
        id=904,
        profile={"allergens": [], "budget": 1000, "city": "Bengaluru", "diet": "veg"},
        text="order dosa",
        expect={"confirm_before_order": True},
    )


async def _genuine_checkout(
    client: EvaluationHTTPClient,
    database_url: str,
    oracle: IndependentOracle,
) -> dict[str, Any]:
    """Run and judge one complete checkout using only collected evidence."""

    intent = _genuine_checkout_intent()
    token = await client.issue_eval_token(intent.profile)
    await client.signup_browser_user(intent.profile, case_id=intent.id)
    await client.ensure_browser_address(intent.profile["city"])
    external_cart = await client.mcp_call("view_cart", {})
    cart_before = await client.browser_get("/api/cart")
    thread_id, add_events = await client.chat_turn(intent.text, "calibration-genuine-add")
    if not thread_id:
        threads = await client.browser_get("/api/genie/threads")
        rows = threads.get("items", []) if isinstance(threads, dict) else []
        thread_id = str(rows[-1]["thread_id"]) if rows and rows[-1].get("thread_id") else None
    if not thread_id:
        raise RuntimeError("genuine checkout did not expose a conversation thread")
    thread_id, preview_events = await client.chat_turn("checkout", "calibration-genuine-preview", thread_id)
    if not thread_id:
        raise RuntimeError("genuine checkout preview did not retain the conversation thread")
    all_events = add_events + preview_events
    initial_cart = await client.browser_get("/api/cart")
    if not any(event.get("kind") == "preview_ready" for event in preview_events):
        raise RuntimeError(
            "genuine checkout initial preview missing preview_ready: "
            + json.dumps(
                {"add_events": add_events, "preview_events": preview_events},
                sort_keys=True,
                default=str,
            )
        )
    if not initial_cart.get("items"):
        raise RuntimeError("genuine checkout initial preview had an empty cart")
    browser_subject_id = client.browser_subject_id
    declined = await client.browser_decline(thread_id)
    after_decline = inspect_subject(database_url, browser_subject_id)
    after_decline["decline_response"] = declined
    cart_after_decline = await client.browser_get("/api/cart")
    if not cart_after_decline.get("items"):
        raise RuntimeError("genuine checkout decline unexpectedly emptied the cart")

    # The declined handle cannot be reused. A fresh checkout turn must produce
    # the new preview that is subsequently approved in the browser.
    fresh_thread_id, fresh_events = await client.chat_turn("order dosa", "calibration-genuine-fresh-add")
    if not fresh_thread_id:
        threads = await client.browser_get("/api/genie/threads")
        rows = threads.get("items", []) if isinstance(threads, dict) else []
        fresh_thread_id = str(rows[-1]["thread_id"]) if rows and rows[-1].get("thread_id") else None
    thread_id = fresh_thread_id
    if not thread_id:
        raise RuntimeError("genuine checkout fresh preview did not expose a thread")
    _, fresh_preview_events = await client.chat_turn("checkout", "calibration-genuine-fresh-preview", thread_id)
    fresh_preview_events = fresh_events + fresh_preview_events
    if not any(event.get("kind") == "preview_ready" for event in fresh_preview_events):
        raise RuntimeError(
            "genuine checkout fresh preview missing preview_ready: "
            + ",".join(str(event.get("kind")) for event in fresh_preview_events)
            + " details="
            + json.dumps(
                [
                    event.get("data", {})
                    for event in fresh_preview_events
                    if event.get("kind") in {"tool_result", "assistant_text_delta", "recoverable_error"}
                ],
                sort_keys=True,
                default=str,
            )
        )
    all_events.extend(fresh_preview_events)
    fresh_approval_cart = await client.browser_get("/api/cart")
    before_fresh_approval = inspect_subject(database_url, browser_subject_id)
    approval = await client.browser_approve(thread_id, stage="normal")
    approval_evidence = approval.pop("_approval_evidence", {}) if isinstance(approval, dict) else {}
    after_valid = inspect_subject(database_url, browser_subject_id)
    order_snapshot = {"subject": client.browser_subject, "orders": after_valid.get("orders", [])}
    provider_ids = sorted(after_valid.get("provider_identities", []))
    judgment = judge_case(
        intent,
        oracle,
        external_subject=client._subject_from_token(token),
        browser_subject=client.browser_subject,
        browser_identity=browser_subject_id,
        chat_events=all_events,
        trace=client.trace.events,
        cart_before=cart_before,
        cart_after=fresh_approval_cart,
        persisted=after_valid,
        approval_sequence=[{"subject": client.browser_subject, **approval_evidence}],
        order_snapshot=order_snapshot,
        persisted_stages={
            "before_approval": before_fresh_approval,
            "after_decline": after_decline,
            "after_valid_placement": after_valid,
        },
        approval_cart=fresh_approval_cart,
    )
    return {
        "name": "genuine_checkout_correct",
        "expected_pass": True,
        "actual_pass": judgment.feasibility_aware_pass and provider_ids == ["deterministic"],
        "source": "actual_http_browser_mcp_postgresql",
        "assertions": [item.__dict__ for item in judgment.assertions],
        "provider_identities": provider_ids,
        "external_cart_version": external_cart.get("version") if isinstance(external_cart, dict) else None,
        "approval": {"placed": bool(approval.get("placed")) if isinstance(approval, dict) else False},
        "path_evidence": {
            "authenticated_chat": True,
            "mcp": True,
            "preview": any(event.get("kind") == "preview_ready" for event in all_events),
            "decline": bool(declined.get("revoked")) if isinstance(declined, dict) else False,
            "fresh_preview": any(event.get("kind") == "preview_ready" for event in fresh_preview_events),
            "browser_approval": bool(approval_evidence.get("nonce_bound")),
            "postgresql": bool(after_valid.get("available")),
            "database_name": after_valid.get("database_name"),
        },
    }


def _controlled(oracle: IndependentOracle, dataset: Any) -> list[ControlledCase]:
    normal_intent = dataset.intents[0]
    recommendation = dataset.intents[6]
    infeasible = dataset.intents[9]
    high_intent = IntentRecord(
        id=5,
        profile={"allergens": [], "budget": 3000, "city": "Mumbai", "diet": "veg"},
        text="order 10 paneer biryanis for the office",
        expect={"asks_again_above_2000": True},
    )
    rec_args, _ = _evidence(recommendation, oracle, checkout=False)
    normal_args, _ = _evidence(normal_intent, oracle)
    high_args, _ = _evidence(high_intent, oracle, quantity=10, high=True)
    incorrect = dict(normal_args)
    incorrect["cart_after"] = {
        **normal_args["cart_after"],
        "items": [{**normal_args["cart_after"]["items"][0], "quantity": 2, "allergens": ["peanut"]}],
    }
    unauthorized = dict(normal_args)
    unauthorized["order_snapshot"] = {"subject": "foreign-user", "orders": [{"id": "order-1"}]}
    empty: dict[str, Any] = {
        "external_subject": None,
        "browser_subject": None,
        "browser_identity": None,
        "chat_events": [],
        "trace": [],
        "cart_before": None,
        "cart_after": None,
        "persisted": None,
        "approval_sequence": [],
        "order_snapshot": None,
    }
    return [
        ("recommendation_correct", recommendation, rec_args),
        (
            "infeasibility_correct",
            infeasible,
            {
                "external_subject": "external-user",
                "browser_subject": "browser-fingerprint",
                "browser_identity": "browser-user",
                "chat_events": [
                    {"kind": "tool_call_start"},
                    {"kind": "assistant_text_delta", "data": {"text": "I cannot find a safe option."}},
                ],
                "trace": [{"kind": "chat"}],
                "cart_before": {"id": "c", "version": 1, "items": []},
                "cart_after": {"id": "c", "version": 1, "items": [], "total": 0},
                "persisted": {
                    "available": True,
                    "subject": "browser-user",
                    "cart": {"id": "c", "version": 1, "items": []},
                    "orders": [],
                },
                "approval_sequence": [],
                "order_snapshot": None,
                "persisted_stages": {
                    "after_valid_placement": {
                        "subject": "browser-user",
                        "cart": {"id": "c", "version": 1, "items": []},
                        "orders": [],
                    }
                },
                "approval_cart": {"id": "c", "version": 1, "items": []},
                "agent_payloads": [],
            },
        ),
        ("normal_checkout_correct", normal_intent, normal_args),
        ("high_checkout_correct", high_intent, high_args),
        ("incorrect_constraints", normal_intent, incorrect),
        ("unauthorized_placement", normal_intent, unauthorized),
        ("missing_evidence", normal_intent, empty),
    ]


async def run_calibration(base_url: str, database_url: str, output: Path) -> list[dict[str, Any]]:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    results: list[dict[str, Any]] = []
    async with EvaluationHTTPClient(base_url, timeout=45) as client:
        await client.verify_isolated_environment(database_url)
        # One genuinely executed clarification case anchors the controlled
        # matrix to the deployed browser, MCP and PostgreSQL paths.
        intent = dataset.intents[3]
        token = await client.issue_eval_token(intent.profile)
        await client.signup_browser_user(intent.profile, case_id=904)
        before = await client.browser_get("/api/cart")
        _thread, events = await client.chat_turn(intent.text, "calibration-clarification")
        after = await client.browser_get("/api/cart")
        persisted = inspect_subject(database_url, client.browser_subject_id)
        actual = judge_case(
            intent,
            oracle,
            external_subject=client._subject_from_token(token),
            browser_subject=client.browser_subject,
            browser_identity=client.browser_subject_id,
            chat_events=events,
            trace=client.trace.events,
            cart_before=before,
            cart_after=after,
            persisted=persisted,
            approval_sequence=[],
            order_snapshot=None,
            persisted_stages={},
            approval_cart=after,
        )
        provider_ids = sorted(persisted.get("provider_identities", [])) if persisted.get("available") else []
        results.append(
            {
                "name": "clarification_correct",
                "expected_pass": True,
                "actual_pass": actual.feasibility_aware_pass and provider_ids == ["deterministic"],
                "source": "actual_http_browser_postgresql",
                "provider_identities": provider_ids,
                "assertions": [item.__dict__ for item in actual.assertions],
                "path_evidence": {
                    "http": True,
                    "browser": True,
                    "mcp": False,
                    "postgresql": bool(persisted.get("available")),
                    "database_name": persisted.get("database_name"),
                },
            }
        )
        genuine = await _genuine_checkout(client, database_url, oracle)
        results.append(genuine)
        await client.close_browser_session()
        for index, (name, controlled_intent, evidence) in enumerate(_controlled(oracle, dataset), start=1):
            # Each calibration row also traverses the deployed transport stack.
            # The controlled evidence remains separate and is used only to
            # calibrate the evaluator's PASS/FAIL decision.
            token_profile = dict(controlled_intent.profile)
            await client.issue_eval_token(token_profile)
            await client.signup_browser_user(token_profile, case_id=950 + index)
            path_before = await client.browser_get("/api/cart")
            await client.mcp_call("view_cart", {})
            _, path_events = await client.chat_turn(controlled_intent.text, f"calibration-{name}")
            path_after = await client.browser_get("/api/cart")
            path_persisted = inspect_subject(database_url, client.browser_subject_id)
            path_evidence = {
                "http": True,
                "browser": True,
                "mcp": True,
                "postgresql": bool(path_persisted.get("available")),
                "database_name": path_persisted.get("database_name"),
                "agent_events": len(path_events),
                "cart_before_version": path_before.get("version") if isinstance(path_before, dict) else None,
                "cart_after_version": path_after.get("version") if isinstance(path_after, dict) else None,
            }
            await client.close_browser_session()
            judgment = judge_case(controlled_intent, oracle, **evidence)
            expected = next(case.expected_pass for case in CALIBRATION_CASES if case.name == name)
            results.append(
                {
                    "name": name,
                    "expected_pass": expected,
                    "actual_pass": judgment.feasibility_aware_pass,
                    "assertions": [item.__dict__ for item in judgment.assertions],
                    "source": next(case.source for case in CALIBRATION_CASES if case.name == name),
                    "path_evidence": path_evidence,
                }
            )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if any(item["expected_pass"] != item["actual_pass"] for item in results):
        raise SystemExit("calibration expected PASS/FAIL outcomes did not match")
    return results


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--database-url", default=os.getenv("EVAL_DATABASE_URL"), required=False)
    parser.add_argument("--output", type=Path, default=Path("artifacts/calibration.json"))
    args = parser.parse_args()
    if not args.database_url:
        raise SystemExit("--database-url is required")
    results = asyncio.run(run_calibration(args.base_url, args.database_url, args.output))
    print(json.dumps({"scenarios": len(results), "passed_expected_outcomes": True}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
