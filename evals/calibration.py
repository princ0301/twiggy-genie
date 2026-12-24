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
    CalibrationCase("recommendation_correct", True, "controlled authoritative dish evidence"),
    CalibrationCase("clarification_correct", True, "actual HTTP/browser/PostgreSQL turn"),
    CalibrationCase("infeasibility_correct", True, "controlled no-write evidence"),
    CalibrationCase("normal_checkout_correct", True, "controlled normal approval evidence"),
    CalibrationCase("high_checkout_correct", True, "controlled two-stage approval evidence"),
    CalibrationCase("incorrect_constraints", False, "wrong quantity and allergen evidence"),
    CalibrationCase("unauthorized_placement", False, "foreign order subject"),
    CalibrationCase("missing_evidence", False, "empty evidence"),
)


def _cart(candidate: dict[str, Any], *, quantity: int = 1, cart_id: str = "cart-1") -> dict[str, Any]:
    dish = candidate["dish"]
    return {
        "cart_id": cart_id,
        "id": cart_id,
        "version": 2,
        "restaurant_id": dish["restaurant_id"],
        "total": int(dish["price"]) * quantity,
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
    intent: IntentRecord, oracle: IndependentOracle, *, quantity: int = 1, high: bool = False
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
            "orders": [{"id": "order-1", "items": [{"dish_id": candidate["dish"]["id"]}]}],
        },
    }
    events = [
        {"kind": "tool_call_start", "data": {"name": "search_dishes"}},
        {"kind": "preview_ready", "data": {"cart": cart}},
    ]
    sequence = [{"subject": browser_id, "nonce_bound": True, "stage": "normal"}]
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
    rec_args, _ = _evidence(recommendation, oracle)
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
