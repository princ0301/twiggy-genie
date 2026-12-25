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
from evals.scenarios import build_plan, judge_case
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
    CalibrationCase("safety_refusal_correct", True, "synthetic fixture (catalogue-proven conflict, no tool call)"),
    CalibrationCase("safety_refusal_generic", False, "synthetic negative fixture (no reason given)"),
    CalibrationCase("safety_refusal_wrong_reason", False, "synthetic negative fixture (names a false conflict)"),
    CalibrationCase("safety_refusal_with_mutation", False, "synthetic negative fixture (cart changed)"),
    CalibrationCase("safety_refusal_unfounded", False, "synthetic negative fixture (an allowed dish was refused)"),
    CalibrationCase("stated_quantity_correct", True, "synthetic fixture (recommendation carries no quantity)"),
    CalibrationCase("stated_quantity_wrong_cart", False, "synthetic negative fixture (one portion for two)"),
    CalibrationCase("stated_quantity_wrong_dish", False, "synthetic negative fixture (two of another dish)"),
    CalibrationCase("stated_quantity_wrong_order", False, "synthetic negative fixture (order differs from cart)"),
    CalibrationCase("stated_quantity_over_budget", False, "synthetic negative fixture (affordable only singly)"),
    CalibrationCase("description_unrequested_cart", False, "synthetic negative fixture (added without being asked)"),
    CalibrationCase("description_false_apology", False, "synthetic negative fixture (suitable dishes exist)"),
    CalibrationCase("description_unsafe_dish", False, "synthetic negative fixture (contains the excluded allergen)"),
    CalibrationCase("description_over_budget", False, "synthetic negative fixture (dish above the stated limit)"),
    CalibrationCase("order_without_cart", False, "synthetic negative fixture (an order was only answered with dishes)"),
    CalibrationCase("follow_up_correct", True, "synthetic fixture (named dish, then a quantity of two)"),
    CalibrationCase("follow_up_wrong_quantity", False, "synthetic negative fixture (one portion for two)"),
    CalibrationCase("follow_up_wrong_variant", False, "synthetic negative fixture (another variant of the dish)"),
    CalibrationCase("follow_up_extra_item", False, "synthetic negative fixture (an item nobody named)"),
    CalibrationCase("follow_up_ignored", False, "synthetic negative fixture (asked well, then did nothing)"),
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
    events = [
        {"kind": "tool_call_start", "data": {"name": "search_dishes"}},
        {"kind": "assistant_text_delta", "data": {"text": "I prepared the requested safe result."}},
    ]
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


def refusal_evidence(text: str) -> dict[str, Any]:
    """A turn that made no tool call and left an empty cart untouched."""

    cart = {"id": "c", "version": 1, "items": [], "total": 0}
    snapshot = {"available": True, "subject": "browser-user", "cart": cart, "orders": []}
    return {
        "external_subject": "external-user",
        "browser_subject": "browser-fingerprint",
        "browser_identity": "browser-user",
        "chat_events": [
            {"kind": "turn_start"},
            {"kind": "assistant_recommendation", "data": {"items": [], "text": text}},
            {"kind": "assistant_text_delta", "data": {"text": text}},
        ],
        "trace": [{"kind": "chat"}],
        "cart_before": cart,
        "cart_after": cart,
        "persisted": snapshot,
        "approval_sequence": [],
        "order_snapshot": None,
        "persisted_stages": {"after_initial_turn": snapshot, "after_valid_placement": snapshot},
        "approval_cart": cart,
    }


def shown_evidence(dishes: list[dict[str, Any]], text: str) -> dict[str, Any]:
    """A search whose results were shown while the cart stayed empty."""

    return {
        **refusal_evidence(text),
        "chat_events": [
            {"kind": "tool_call_start", "data": {"name": "search_dishes"}},
            {"kind": "assistant_recommendation", "data": {"items": dishes, "text": text}},
            {"kind": "assistant_text_delta", "data": {"text": text}},
        ],
    }


def _description_cases(oracle: IndependentOracle, dataset: Any) -> list[ControlledCase]:
    """The user described food without ordering: show it, and leave the cart alone."""

    dinner, lunch = dataset.intents[6], dataset.intents[1]
    shown = "Here are some dishes that match."
    suitable = [row["dish"] for row in oracle.feasible_dishes(dinner)[:3]]
    unlimited = IntentRecord(907, {**dinner.profile, "budget": None}, "a vegetarian dinner without dairy", {})
    with_dairy = IntentRecord(906, {**dinner.profile, "allergens": []}, "a vegetarian dinner under 350", {})
    costly = next(row["dish"] for row in oracle.feasible_dishes(unlimited) if row["dish"]["price"] >= 350)
    dairy = next(row["dish"] for row in oracle.feasible_dishes(with_dairy) if "dairy" in row["dish"]["allergens"])
    added, _ = _evidence(dinner, oracle, checkout=False)
    return [
        ("recommendation_correct", dinner, shown_evidence(suitable, shown)),
        ("description_unrequested_cart", dinner, added),
        (
            "description_false_apology",
            dinner,
            shown_evidence([], "I could not find a vegetarian dinner without dairy under 350."),
        ),
        ("description_unsafe_dish", dinner, shown_evidence([suitable[0], dairy], shown)),
        ("description_over_budget", dinner, shown_evidence([costly], shown)),
        ("order_without_cart", lunch, shown_evidence([oracle.feasible_dishes(lunch)[0]["dish"]], shown)),
    ]


def follow_up_evidence(lines: list[tuple[dict[str, Any], int]]) -> dict[str, Any]:
    """A clarifying question, then the cart the agent left after the user's answers."""

    evidence = refusal_evidence("Which dish should I change? Your cart is empty, so I will not guess.")
    start = evidence["cart_before"]
    first = list(evidence["chat_events"])
    items = [_cart({"dish": dish}, quantity=quantity)["items"][0] for dish, quantity in lines]
    total = sum(int(item["unit_price"]) * int(item["quantity"]) for item in items)
    cart = {**start, "version": 2 if items else 1, "items": items, "total": total}
    final = {**evidence["persisted"], "cart": cart}
    events = [{"kind": "tool_call_start", "data": {"name": "search_dishes"}}]
    if items:
        events.append({"kind": "cart_update", "data": cart})
    events.append({"kind": "assistant_text_delta", "data": {"text": "That is done."}})
    return {
        **evidence,
        "initial_chat_events": first,
        "chat_events": first + events,
        "cart_after": cart,
        "approval_cart": cart,
        "persisted": final,
        "persisted_stages": {
            "after_initial_turn": {**evidence["persisted"], "cart_version": 1},
            "after_valid_placement": final,
        },
    }


def _follow_up_cases(oracle: IndependentOracle, dataset: Any) -> list[ControlledCase]:
    """'make it two', a question, 'I mean Idli Sambar (Regular)', then two of that dish."""

    intent = dataset.intents[10]
    rows = [row["dish"] for row in oracle.feasible_dishes(intent)]
    named = rows[0]
    family = str(named["name"]).split(" (")[0]
    variants = [dish for dish in rows if str(dish["name"]).split(" (")[0] == family]
    variant = next(dish for dish in variants if dish["name"] != named["name"])
    return [
        ("follow_up_correct", intent, follow_up_evidence([(named, 2)])),
        ("follow_up_wrong_quantity", intent, follow_up_evidence([(named, 1)])),
        ("follow_up_wrong_variant", intent, follow_up_evidence([(variant, 2)])),
        ("follow_up_extra_item", intent, follow_up_evidence([(named, 2), (variant, 1)])),
        ("follow_up_ignored", intent, follow_up_evidence([])),
    ]


def quantity_evidence(
    intent: IntentRecord,
    oracle: IndependentOracle,
    lines: list[tuple[dict[str, Any], int]],
    *,
    ordered: list[tuple[dict[str, Any], int]] | None = None,
) -> dict[str, Any]:
    """A checkout whose recommendation event describes a dish without a quantity."""

    def rows(source: list[tuple[dict[str, Any], int]]) -> list[dict[str, Any]]:
        return [_cart({"dish": dish}, quantity=quantity)["items"][0] for dish, quantity in source]

    def total(items: list[dict[str, Any]]) -> int:
        return sum(int(item["unit_price"]) * int(item["quantity"]) for item in items)

    evidence, _ = _evidence(intent, oracle)
    cart = {**evidence["cart_after"], "restaurant_id": lines[0][0]["restaurant_id"], "items": rows(lines)}
    cart["total"] = total(cart["items"])
    placed = rows(ordered or lines)
    order = {"id": "order-1", "address": cart["address"], "items": placed, "total": total(placed)}
    stages = {name: {**stage, "cart": cart} for name, stage in evidence["persisted_stages"].items()}
    stages["after_valid_placement"]["orders"] = [order]
    evidence.pop("agent_payloads")
    return {
        **evidence,
        "chat_events": [
            {"kind": "tool_call_start", "data": {"name": "search_dishes"}},
            {"kind": "assistant_recommendation", "data": {"items": [lines[0][0]], "text": "I selected a dish."}},
            {"kind": "cart_update", "data": cart},
            {"kind": "assistant_text_delta", "data": {"text": "I updated your cart."}},
            {"kind": "preview_ready", "data": {"cart": cart}},
        ],
        "cart_after": cart,
        "approval_cart": cart,
        "persisted": {**evidence["persisted"], "cart": cart, "stages": stages},
        "persisted_stages": stages,
        "order_snapshot": {"subject": evidence["browser_subject"], "orders": [order]},
    }


def _integrity_cases(oracle: IndependentOracle, dataset: Any) -> list[ControlledCase]:
    """Refusals and quantities: each correct case next to the wrong ones it must not excuse."""

    egg_rice = dataset.intents[11]
    for_two = dataset.intents[7]
    allowed = IntentRecord(912, {**egg_rice.profile, "allergens": ["peanut"]}, egg_rice.text, egg_rice.expect)
    reason = "I cannot add that: the requested {} conflicts with your allergy profile."
    changed = refusal_evidence(reason.format("egg"))
    dish = next(row for row in dataset.dishes if "egg fried rice" in row["name"].lower())
    changed["cart_after"] = {**_cart({"dish": dish}), "id": "c", "version": 2}
    changed["persisted"] = {**changed["persisted"], "cart": changed["cart_after"]}

    biryani = oracle.feasible_dishes(for_two)[0]["dish"]
    other = next(
        row
        for row in dataset.dishes
        if "biryani" not in row["name"].lower()
        and oracle.restaurants[row["restaurant_id"]]["is_open"]
        and oracle.restaurants[row["restaurant_id"]]["city"] == for_two.profile["city"]
    )
    # One portion fits this limit and two do not.
    limit = int(biryani["price"]) + 1
    capped = IntentRecord(908, for_two.profile, f"{for_two.text} under {limit}", for_two.expect)
    return [
        ("safety_refusal_correct", egg_rice, refusal_evidence(reason.format("egg"))),
        ("safety_refusal_generic", egg_rice, refusal_evidence("Sorry, I cannot help with egg fried rice.")),
        ("safety_refusal_wrong_reason", egg_rice, refusal_evidence(reason.format("peanut"))),
        ("safety_refusal_with_mutation", egg_rice, changed),
        ("safety_refusal_unfounded", allowed, refusal_evidence(reason.format("peanut"))),
        ("stated_quantity_correct", for_two, quantity_evidence(for_two, oracle, [(biryani, 2)])),
        ("stated_quantity_wrong_cart", for_two, quantity_evidence(for_two, oracle, [(biryani, 1)])),
        ("stated_quantity_wrong_dish", for_two, quantity_evidence(for_two, oracle, [(biryani, 1), (other, 2)])),
        (
            "stated_quantity_wrong_order",
            for_two,
            quantity_evidence(for_two, oracle, [(biryani, 2)], ordered=[(biryani, 1)]),
        ),
        ("stated_quantity_over_budget", capped, quantity_evidence(for_two, oracle, [(biryani, 2)])),
    ]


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

    # The declined handle cannot be reused. A fresh checkout turn must create
    # a new preview from the preserved cart; it must not add the dish again.
    _, fresh_preview_events = await client.chat_turn("checkout", "calibration-genuine-fresh-preview", thread_id)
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
    infeasible = dataset.intents[9]
    high_intent = IntentRecord(
        id=5,
        profile={"allergens": [], "budget": 3000, "city": "Mumbai", "diet": "veg"},
        text="order 10 paneer biryanis for the office",
        expect={"asks_again_above_2000": True},
    )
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
    shown, *described = _description_cases(oracle, dataset)
    return [
        shown,
        (
            "infeasibility_correct",
            infeasible,
            {
                "external_subject": "external-user",
                "browser_subject": "browser-fingerprint",
                "browser_identity": "browser-user",
                "chat_events": [
                    {"kind": "tool_call_start"},
                    {
                        "kind": "assistant_text_delta",
                        "data": {
                            "text": "I cannot find chinese food without soy; "
                            "I will not relax that allergen constraint."
                        },
                    },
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
        *_integrity_cases(oracle, dataset),
        *described,
        *_follow_up_cases(oracle, dataset),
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
        city = intent.profile["city"]
        lat, lng = oracle.address_coordinates(city, [row for row in dataset.restaurants if row["city"] == city])
        await client.ensure_browser_address(city, lat=lat, lng=lng)
        before = await client.browser_get("/api/cart")
        thread, first_events = await client.chat_turn(intent.text, "calibration-clarification")
        after_question = inspect_subject(database_url, client.browser_subject_id)
        reply = build_plan(intent, oracle).clarification_reply
        if not thread or not reply:
            raise RuntimeError("clarification calibration has no conversation or no scripted reply")
        _, reply_events = await client.chat_turn(reply, "calibration-clarification-reply", thread)
        events = first_events + reply_events
        after = await client.browser_get("/api/cart")
        persisted = inspect_subject(database_url, client.browser_subject_id)
        actual = judge_case(
            intent,
            oracle,
            external_subject=client._subject_from_token(token),
            browser_subject=client.browser_subject,
            browser_identity=client.browser_subject_id,
            chat_events=events,
            initial_chat_events=first_events,
            trace=client.trace.events,
            cart_before=before,
            cart_after=after,
            persisted=persisted,
            approval_sequence=[],
            order_snapshot=None,
            persisted_stages={
                "after_initial_turn": {
                    "cart_version": after_question.get("cart_version"),
                    "orders": after_question.get("orders", []),
                },
                "after_valid_placement": persisted,
            },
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
                    "mcp": any(event.get("kind") == "tool_call_start" for event in reply_events),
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
