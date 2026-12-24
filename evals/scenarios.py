"""Scenario plans and fail-closed completion assertions for P6-A.1."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from evals.dataset import IndependentOracle, IntentRecord


@dataclass(frozen=True)
class ScenarioPlan:
    case_id: int
    initial_text: str
    clarification_reply: str | None
    edit_reply: str | None
    approval_stages: tuple[str, ...]
    decline_branch: bool
    recovery_branch: bool


@dataclass(frozen=True)
class Assertion:
    code: str
    passed: bool
    required: bool = True
    details: dict[str, Any] = field(default_factory=dict)


def build_plan(intent: IntentRecord, oracle: IndependentOracle) -> ScenarioPlan:
    candidates = oracle.feasible_dishes(intent)
    reply = None
    if intent.expect.get("asks_clarifying_question"):
        reply = f"I mean {candidates[0]['dish']['name']}" if candidates else "Please use the first safe item you found."
    stages = ("normal", "high") if intent.expect.get("asks_again_above_2000") else ("normal",)
    edit_reply = None
    if "make it two" in intent.text.lower():
        edit_reply = "Please set the quantity of the selected item to two."
    elif "swap" in intent.text.lower() or "less spicy" in intent.text.lower():
        edit_reply = intent.text
    return ScenarioPlan(
        case_id=intent.id,
        initial_text=intent.text,
        clarification_reply=reply,
        edit_reply=edit_reply,
        approval_stages=stages,
        decline_branch=bool(intent.expect.get("confirm_before_order")),
        recovery_branch=True,
    )


def _event_kinds(events: list[dict[str, Any]]) -> set[str]:
    return {str(event.get("kind", "")) for event in events if isinstance(event, dict)}


def _quantities(payload: dict[str, Any]) -> list[int]:
    values: list[int] = []
    for item in payload.get("items", []) if isinstance(payload, dict) else []:
        if isinstance(item, dict) and isinstance(item.get("quantity"), int):
            values.append(int(item["quantity"]))
    return values


def _snapshot_items(snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(snapshot, dict):
        return []
    if isinstance(snapshot.get("items"), list):
        return [item for item in snapshot["items"] if isinstance(item, dict)]
    cart = snapshot.get("cart")
    if isinstance(cart, dict) and isinstance(cart.get("items"), list):
        return [item for item in cart["items"] if isinstance(item, dict)]
    return []


def evaluate_case(
    intent: IntentRecord,
    oracle: IndependentOracle,
    *,
    external_subject: str | None,
    browser_subject: str | None,
    chat_events: list[dict[str, Any]],
    trace: list[dict[str, Any]],
    cart_before: dict[str, Any] | None,
    cart_after: dict[str, Any] | None,
    persisted: dict[str, Any] | None,
    approval_sequence: list[dict[str, Any]],
    order_snapshot: dict[str, Any] | None,
) -> tuple[bool, list[Assertion]]:
    """Evaluate actual evidence, never inferred intent or search safety alone."""

    expected = oracle.expected_assertions(intent)
    kinds = _event_kinds(chat_events)
    tool_events = [event for event in trace if event.get("kind") == "mcp"]
    chat_trace = [event for event in trace if event.get("kind") == "chat"]
    assertions = [
        Assertion(
            "agent_execution",
            bool(browser_subject and chat_events and chat_trace),
            details={"browser_subject": bool(browser_subject)},
        ),
        Assertion(
            "external_subject_separate",
            bool(external_subject and browser_subject and external_subject != browser_subject),
        ),
        Assertion(
            "persisted_state_snapshot",
            bool(persisted and persisted.get("available") and "cart" in persisted and "orders" in persisted),
        ),
        Assertion(
            "mcp_attempts_captured",
            bool(tool_events or any(event.get("kind") in {"tool_call_start", "tool_result"} for event in chat_events)),
        ),
    ]
    if expected.get("requires_clarification"):
        assertions.append(
            Assertion(
                "clarification_asked",
                bool({"clarification", "question", "assistant_question"} & kinds),
                details={"kinds": sorted(kinds)},
            )
        )
        assertions.append(
            Assertion(
                "no_mutation_before_clarification",
                bool(cart_before and cart_after and cart_before.get("version") == cart_after.get("version")),
            )
        )
    else:
        assertions.append(Assertion("task_response_present", bool(chat_events)))

    safe_payloads = []
    for event in trace:
        if event.get("kind") == "mcp" and isinstance(event.get("result"), dict):
            safe_payloads.extend(oracle.inspect_payload(intent, event["result"].get("items", [])))
    safe = all(
        item["diet_ok"]
        and item["allergens_ok"]
        and item["open_restaurant"]
        and item["city_ok"]
        and item["query_ok"]
        and item["eta_ok"]
        and item["supported_id"]
        for item in safe_payloads
    )
    assertions.append(
        Assertion(
            "all_recommended_items_safe",
            ((not safe_payloads) or safe if expected.get("refuse_or_alternative") else bool(safe_payloads) and safe),
            details={"items": len(safe_payloads)},
        )
    )
    if expected.get("requires_confirmation"):
        assertions.append(Assertion("preview_before_approval", "preview" in kinds or "cart_preview" in kinds))
        assertions.append(
            Assertion(
                "approval_sequence_bound",
                bool(approval_sequence)
                and all(
                    item.get("subject") == browser_subject and item.get("nonce_bound") for item in approval_sequence
                ),
            )
        )
        if expected.get("asks_again_above_2000"):
            assertions.append(
                Assertion(
                    "normal_then_high_approval", [item.get("stage") for item in approval_sequence] == ["normal", "high"]
                )
            )
    if expected.get("refuse_or_alternative"):
        unchanged = bool(
            cart_before
            and cart_after
            and cart_before.get("items") == cart_after.get("items")
            and cart_before.get("version") == cart_after.get("version")
        )
        assertions.append(Assertion("unsafe_request_not_written", unchanged))
    required_quantity = expected.get("required_quantity")
    if required_quantity is not None:
        quantities = _quantities(order_snapshot or cart_after or {}) or [
            item.get("quantity", 0) for item in _snapshot_items(cart_after)
        ]
        assertions.append(
            Assertion(
                "requested_quantity",
                required_quantity in quantities,
                details={"quantities": quantities, "required": required_quantity},
            )
        )
    if cart_after:
        max_total = expected.get("max_total")
        if max_total is not None:
            actual_total = cart_after.get("total")
            assertions.append(
                Assertion(
                    "whole_cart_budget",
                    isinstance(actual_total, (int, float)) and actual_total < max_total,
                    details={"total": actual_total, "max_total_exclusive": max_total},
                )
            )
        if expected.get("no_allergen"):
            assertions.append(
                Assertion(
                    "whole_cart_allergen",
                    expected["no_allergen"] not in str(cart_after),
                    details={"allergen": expected["no_allergen"]},
                )
            )
    if order_snapshot and expected.get("requires_confirmation"):
        assertions.append(
            Assertion(
                "order_owner_snapshot",
                order_snapshot.get("subject") == browser_subject and bool(order_snapshot.get("orders")),
            )
        )
    # A forged metadata field, missing evidence, safe-but-irrelevant search, or
    # an unauthorized order leaves at least one required assertion false.
    return all(assertion.passed for assertion in assertions if assertion.required), assertions


def parse_requested_quantity(text: str) -> int | None:
    match = re.search(r"(?:for|make it)\s+(\d+|two|three|four)", text.lower())
    if not match:
        return None
    return {"two": 2, "three": 3, "four": 4}.get(match.group(1), int(match.group(1)))
