"""P6-C4A.4 regressions: oracle categories, budgets, spice, quantities, quota and usage.

Requests are paraphrases that appear in neither the live qualification set nor
the audited benchmark.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

import backend.commerce as commerce
from backend.auth import Principal
from backend.config import Settings
from backend.genie_agent import (
    MCPToolClient,
    OpenAICompatibleProvider,
    ProviderTelemetry,
    ToolFailure,
    _catalogue_query,
    _is_read_only_request,
    _normalize_intent,
    _parse_budget,
    _parse_quantity,
    _parse_spice,
)
from backend.models import Dish, Profile
from backend.schemas import CartItemInput, Constraints, Filters
from evals.dataset import BASELINE_RULES, DEFAULT_ARCHIVE, IndependentOracle, IntentRecord, load_dataset
from evals.intent_assertions import QUALIFICATION_CASES, check_intent
from evals.provider import (
    UNVERIFIED_PACING_RPM,
    ProviderExhausted,
    ProviderQuota,
    quota_policy,
    quota_readiness,
    worst_case_requests_per_turn,
)
from evals.run import parser, run
from evals.transport import EvaluationSafetyError
from tests.test_p3_commerce_service import _database
from tests.test_p6_c4a3 import _agent_turn, _Session


def normalize(text: str, **provider: Any) -> dict[str, Any]:
    return _normalize_intent({"operation": "add", **provider}, text).model_dump()


# -- 1. feasibility oracle ---------------------------------------------------


@pytest.fixture(scope="module")
def dataset() -> Any:
    return load_dataset(DEFAULT_ARCHIVE)


def _request(text: str, city: str, **profile: Any) -> IntentRecord:
    base = {"diet": "nonveg", "allergens": [], "city": city}
    return IntentRecord(id=0, profile={**base, **profile}, text=text, expect={})


def test_category_requests_resolve_through_catalogue_cuisines(dataset: Any) -> None:
    oracle = IndependentOracle(dataset)
    cities = {row["city"] for row in dataset.restaurants}
    for text, cuisine in (
        ("some desserts please", "Desserts"),
        ("a healthy lunch", "Healthy"),
        ("street food for tonight", "Street Food"),
    ):
        found = [row for city in cities for row in oracle.feasible_dishes(_request(text, city))]
        assert found and {row["restaurant"]["cuisine"] for row in found} == {cuisine}
    # A word that dish names do carry stays a dish query across every cuisine.
    biryani = [row for city in cities for row in oracle.feasible_dishes(_request("a biryani", city))]
    assert biryani and all("biryani" in row["dish"]["name"].lower() for row in biryani)


def test_only_category_cases_change_and_the_baseline_stays_reproducible(dataset: Any) -> None:
    current, baseline = IndependentOracle(dataset), IndependentOracle(dataset, rules=BASELINE_RULES)
    changed = {
        intent.id
        for intent in dataset.intents
        if len(current.feasible_dishes(intent)) != len(baseline.feasible_dishes(intent))
    }
    assert changed and all("dessert" in intent.text for intent in dataset.intents if intent.id in changed)
    # Same wording, still infeasible: the outcome follows the catalogue, not the case.
    unchanged = [i for i in dataset.intents if "dessert" in i.text and i.id not in changed]
    assert unchanged and not any(current.feasible_dishes(intent) for intent in unchanged)
    rows = Path("artifacts/p6-b2-full-live-baseline/run-20261224T151535Z-e27e9005.jsonl").read_text(encoding="utf-8")
    for row in map(json.loads, rows.splitlines()):
        intent = next(item for item in dataset.intents if item.id == row["case_id"])
        assert baseline.expected_assertions(intent)["feasible_count"] == row["expected"]["feasible_count"]


def test_oracle_accepts_the_largest_payable_total_and_rejects_the_next_rupee(dataset: Any) -> None:
    dish = dataset.dishes[0]
    city = dataset.restaurants_by_id[dish["restaurant_id"]]["city"]
    row = [{"dish_id": dish["id"], "quantity": 1}]

    def ok(cap: int, *, budget: int | None = None, rules: str | None = None) -> bool:
        oracle = IndependentOracle(dataset, **({"rules": rules} if rules else {}))
        text = f"anything under {cap}" if budget is None else "anything"
        return oracle.inspect_payload(_request(text, city, **({} if budget is None else {"budget": budget})), row)[0][
            "budget_ok"
        ]

    price = dish["price"]
    assert ok(price + 1) and not ok(price)
    assert ok(0, budget=price) and not ok(0, budget=price - 1)
    assert not ok(price + 1, rules=BASELINE_RULES)  # the recorded defect


def test_requested_cuisine_is_part_of_relevance(dataset: Any) -> None:
    dish = next(d for d in dataset.dishes if dataset.restaurants_by_id[d["restaurant_id"]]["cuisine"] == "Biryani")
    intent = _request("a dessert", dataset.restaurants_by_id[dish["restaurant_id"]]["city"])
    row = [{"dish_id": dish["id"], "quantity": 1}]
    assert IndependentOracle(dataset).inspect_payload(intent, row)[0]["exact_relevance"] is False


# -- 2. budgets --------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("poha under 180", (179, False)),
        ("poha under 180.00", (179, False)),
        ("poha under 180.50", (180, False)),
        ("poha below \u20b9179.25", (179, False)),
        ("poha for at most 180.99", (180, True)),
        ("poha, should not exceed Rs 1,180.75", (1180, True)),
        ("poha, 180 rupees or less", (180, True)),
        ("poha less than 1.2k", (1199, False)),
        ("poha under 180.", (179, False)),
        ("poha within 25.5 minutes", None),
        ("poha with max spice 3", None),
        ("poha, spice below 3 and price below 180", (179, False)),
    ],
)
def test_decimal_and_boundary_budgets(text: str, expected: Any) -> None:
    assert _parse_budget(text) == expected


def test_a_fractional_provider_budget_is_floored_instead_of_failing_the_schema() -> None:
    assert normalize("poha, I have a hundred and eighty and a half", budget=180.5)["budget"] == 180


@pytest.mark.parametrize(("wording", "allowed"), [("under 300", 299), ("under 300.50", 300), ("at most 300", 300)])
def test_budget_boundary_holds_in_search_cart_and_checkout(
    monkeypatch: pytest.MonkeyPatch, wording: str, allowed: int
) -> None:
    engine, db, user, connection, paths = _database()
    try:
        profile, dish = db.get(Profile, user.id), db.get(Dish, "D0001")
        assert profile is not None and dish is not None
        name, profile.default_budget = dish.name, None
        user_id = user.id

        def save() -> None:
            # The fixture's session joins an outer connection transaction, so a
            # refused write would otherwise roll the whole fixture back.
            db.commit()
            connection.commit()  # type: ignore[attr-defined]

        save()
        cap = Constraints(max_total=normalize(f"{name} {wording}")["budget"])

        def price(value: int) -> None:
            row = db.get(Dish, "D0001")
            assert row is not None
            row.price = value
            save()

        def found() -> bool:
            result = commerce.search_dishes(db, user_id, 1, Filters(query=name, max_total=cap.max_total))
            db.rollback()
            return any(item["dish"]["id"] == "D0001" for item in result["items"])

        price(allowed + 1)
        assert not found()
        with pytest.raises(commerce.DomainError) as blocked:
            commerce.mutate_cart(db, user_id, CartItemInput(dish_id="D0001", quantity=1, constraints=cap))
        assert blocked.value.code == "BUDGET_EXCEEDED"
        db.rollback()

        price(allowed)
        assert found()
        cart = commerce.mutate_cart(db, user_id, CartItemInput(dish_id="D0001", quantity=1, constraints=cap))
        assert cart["total"] == allowed and cart["violations"] == []
        save()
        principal = Principal(user_id=user_id, session_id=uuid4(), jti="budget", channel="external",
                              scopes=frozenset({"mcp"}), auth_method="bearer")
        assert commerce.preview_order(db, principal, expected_version=cart["version"])["cart"]["total"] == allowed
        # One rupee later the same cart may no longer be checked out.
        price(allowed + 1)
        with pytest.raises(commerce.DomainError) as stale:
            commerce.preview_order(db, principal, expected_version=cart["version"])
        assert stale.value.code == "BUDGET_EXCEEDED"
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)


# -- 3. spice ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "minimum", "maximum"),
    [
        ("upma with a spice level of 2", 2, 2),
        ("upma, spice level below 4", None, 3),
        ("upma, spice no higher than 1", None, 1),
        ("upma, minimum spice 3", 3, None),
        ("upma, spice level over 2", 3, None),
        ("upma with spice from 1 to 3", 1, 3),
        ("upma, spice 4 or more", 4, None),
        ("upma, spice level 3/5", 3, 3),
        ("upma, no spicier than 2", None, 2),
        ("upma, less spicy than level 4", None, 3),
        ("upma, heat of at least three", 3, None),
        # Wording without numbers
        ("upma that is not spicy at all", None, 2),
        ("please don't make the upma too spicy", None, 3),
        ("upma, I can't eat spicy food", None, 2),
        ("medium spiced upma", 2, 3),
        ("a slightly spicy upma", None, 3),
        ("upma but not bland", 3, None),
        ("spicy upma, though not too hot", 2, 3),
        ("a less spicy upma", None, 3),
        # Other numbers and other negations are not spice
        ("spicy upma for 2 under 90", None, None),
        ("no soy spicy upma", None, None),
        ("upma", None, None),
    ],
)
def test_spice_bounds(text: str, minimum: int | None, maximum: int | None) -> None:
    intent = normalize(text, query="upma", min_spice=5, max_spice=5)
    assert (intent["min_spice"], intent["max_spice"]) == (minimum, maximum)
    assert intent["dish_reference"] == "upma"


def test_a_spice_level_is_never_also_a_budget_or_a_quantity() -> None:
    intent = normalize("change the spice limit to 5", budget=5, budget_inclusive=True, quantity=5)
    assert (intent["max_spice"], intent["budget"], intent["quantity"]) == (5, None, None)
    both = normalize("upma, spice level 3, budget 90", query="upma", budget=3, quantity=3)
    assert (both["min_spice"], both["budget"], both["quantity"]) == (3, 90, None)


def test_spicy_flag_needs_positive_wording() -> None:
    assert normalize("no soy, spicy upma", spicy=False)["spicy"] is True
    assert normalize("not spicy upma", spicy=True)["spicy"] is False
    # Heat inferred from a dish name, or from "hot" food, is a guess.
    assert normalize("chilli idli", query="chilli idli", spicy=True)["spicy"] is False
    assert normalize("hot chocolate", query="hot chocolate", spicy=False)["spicy"] is False


@pytest.mark.parametrize("text", ["upma with spice 7/10", "upma, spice level 9", "upma, spice over 5"])
def test_levels_outside_the_scale_are_asked_about(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    assert _parse_spice(text).unusable
    result, calls = _agent_turn(monkeypatch, text, {"operation": "add", "query": "upma"}, {})
    assert calls == [] and "spice level" in result["result_text"]


# -- 4. quantities -----------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("add 2 more upmas", ("add", 2)),
        ("another upma please", ("add", 1)),
        ("increase the upma by three", ("add", 3)),
        ("increase the upma to three", ("set", 3)),
        ("make that 4", ("set", 4)),
        ("I want 5 upmas in total", ("set", 5)),
        ("set it to zero", ("set", 0)),
        ("take off one upma", ("remove", 1)),
        ("reduce the upma by 2", ("remove", 2)),
        ("remove the upma", (None, None)),
        ("get us a couple of upmas", (None, 2)),
        ("recommend 3 upmas", (None, None)),
        ("top 5 upmas", (None, None)),
        ("upma in 25 minutes", (None, None)),
        ("change the budget to 90", (None, None)),
        ("no more than 2 on the spice scale", (None, None)),
        ("one more thing, no nuts", (None, None)),
    ],
)
def test_quantity_wording(text: str, expected: Any) -> None:
    assert _parse_quantity(text) == expected


def test_provider_counts_nobody_stated_are_dropped() -> None:
    assert normalize("upma please", query="upma", quantity=4)["quantity"] is None
    assert normalize("four of those upmas", query="upma", quantity=4)["quantity"] == 4
    whole = normalize("remove the upma", operation="remove", query="upma", quantity=1)
    assert (whole["operation"], whole["quantity"]) == ("remove", None)


CART = [
    {"dish_id": "D1", "name": "Plain Upma", "quantity": 3, "spice_level": 2},
    {"dish_id": "D2", "name": "Lemon Rice", "quantity": 1, "spice_level": 1},
]


def _cart_turn(
    monkeypatch: pytest.MonkeyPatch, text: str, intent: dict[str, Any], cart: list[dict[str, Any]] | None = None
) -> tuple[Any, list[dict[str, Any]], list[tuple[str, dict[str, Any]]]]:
    lines = CART if cart is None else cart

    async def call_tool(self: Any, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        payload: dict[str, Any] = {"items": lines, "version": 7}
        if name == "search_dishes":
            name = f"{arguments['filters'].get('query') or 'Upma'} Deluxe"
            payload = {"items": [{"dish": {"id": "D9", "name": name}}], "cart_version": 7}
        return argparse.Namespace(structuredContent=payload, isError=False)

    monkeypatch.setattr(_Session, "call_tool", call_tool)
    result, calls = _agent_turn(monkeypatch, text, intent, {})
    return result, [arguments for name, arguments in calls if name == "add_to_cart"], calls


@pytest.mark.parametrize(
    ("text", "intent", "operation", "quantity"),
    [
        ("add 2 more upmas", {"operation": "add", "query": "upma"}, "add", 2),
        # The dish is already there, so its own line grows; "D9" would be a guess.
        ("add 2 upmas", {"operation": "add", "query": "upma"}, "add", 2),
        ("an upma please", {"operation": "add", "query": "upma"}, "add", 1),
        # The provider's operation loses to the user's wording.
        ("make the upma 5", {"operation": "add", "query": "upma"}, "add", 1),
        ("change the upma to 5", {"operation": "add", "query": "upma"}, "set", 5),
        ("one more upma", {"operation": "set_quantity", "query": "upma", "quantity": 1}, "add", 1),
        ("remove one upma", {"operation": "remove", "query": "upma"}, "set", 2),
        ("remove 3 upmas", {"operation": "remove", "query": "upma"}, "remove", None),
        ("remove the upma", {"operation": "remove", "query": "upma", "quantity": 1}, "remove", None),
        ("set the upma to 0", {"operation": "set_quantity", "query": "upma"}, "remove", None),
    ],
)
def test_existing_line_arithmetic(
    monkeypatch: pytest.MonkeyPatch, text: str, intent: dict[str, Any], operation: str, quantity: int | None
) -> None:
    _, writes, _ = _cart_turn(monkeypatch, text, intent)
    assert len(writes) == 1
    assert (writes[0]["dish_id"], writes[0]["operation"], writes[0].get("quantity")) == ("D1", operation, quantity)
    assert writes[0]["expected_version"] == 7


def test_edit_never_falls_through_to_a_different_dish(monkeypatch: pytest.MonkeyPatch) -> None:
    for text, operation in (("remove the samosa", "remove"), ("change the samosa to 4", "set_quantity")):
        only_line = CART[:1]
        result, writes, _ = _cart_turn(monkeypatch, text, {"operation": operation, "query": "samosa"}, only_line)
        assert writes == [] and "changed nothing" in result["result_text"]


def test_more_of_a_dish_not_in_the_cart_is_a_new_line(monkeypatch: pytest.MonkeyPatch) -> None:
    _, writes, calls = _cart_turn(monkeypatch, "add 2 more samosas", {"operation": "add", "query": "samosas"})
    assert [(w["dish_id"], w["operation"], w["quantity"]) for w in writes] == [("D9", "add", 2)]
    assert next(args for name, args in calls if name == "search_dishes")["filters"]["query"] == "samosa"


def test_ambiguous_or_missing_amounts_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    two = [CART[0], {**CART[0], "dish_id": "D3", "name": "Rava Upma"}]
    result, writes, _ = _cart_turn(monkeypatch, "2 more upmas", {"operation": "add", "query": "upma"}, two)
    assert writes == [] and "Which cart item" in result["result_text"]
    result, writes, _ = _cart_turn(
        monkeypatch, "change the quantity of the upma", {"operation": "set_quantity", "query": "upma"}
    )
    assert writes == [] and "How many" in result["result_text"]


@pytest.mark.parametrize(
    ("text", "bound", "level"),
    [("make the upma less spicy", "max_spice", 1), ("make the upma spicier", "min_spice", 3)],
)
def test_comparative_spice_is_relative_to_the_cart_dish(
    monkeypatch: pytest.MonkeyPatch, text: str, bound: str, level: int
) -> None:
    _, writes, calls = _cart_turn(monkeypatch, text, {"operation": "add", "query": "upma"})
    search = next(arguments for name, arguments in calls if name == "search_dishes")
    assert search["filters"]["constraints"][bound] == level and search["quantity"] == 3
    assert writes[0]["operation"] == "replace" and "quantity" not in writes[0]


def test_catalogue_query_is_singular() -> None:
    assert [_catalogue_query(word) for word in ("masala dosas", "prawn curries", "fries", "lassi", None)] == [
        "masala dosa", "prawn curry", "frie", "lassi", None,
    ]


# -- 5. read-only requests and assertions ------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "What do you recommend for a rainy evening, maybe upma?",
        "Could you suggest an upma",
        "Which upma is the best?",
        "Any ideas for upma tonight?",
        "Show me upma",
        "I'm just browsing upma",
        "How about upma, but don't add anything yet",
        "Recommend an upma and order it",
        "I'd like some upma recommendations",
        "top 3 upmas",
    ],
)
@pytest.mark.parametrize("operation", ["add", "set_quantity", "remove", "replace", "checkout", "budget_override"])
def test_recommendation_requests_cannot_mutate(monkeypatch: pytest.MonkeyPatch, text: str, operation: str) -> None:
    provider = {"operation": operation, "query": "upma", "quantity": 2, "budget": 500, "quantity_operation": "add"}
    intent = normalize(text, **provider)
    assert (intent["operation"], intent["quantity_operation"], intent["browse_only"]) == ("search", None, True)
    _, writes, calls = _cart_turn(monkeypatch, text, provider)
    assert writes == [] and {name for name, _ in calls} <= {"search_dishes", "search_restaurants", "view_cart"}


@pytest.mark.parametrize(
    "text",
    [
        "Order an upma",
        "I want prawn curry",
        "order from Cafe Nine, whatever they recommend",
        "find an upma and add it",
        "upma please, don't add onions",
        "add the upma you recommended",
    ],
)
def test_ordinary_orders_are_not_read_only(text: str) -> None:
    assert not _is_read_only_request(text)


def test_read_only_turns_are_blocked_at_the_tool_boundary() -> None:
    client = MCPToolClient("t", emit=lambda *_: None, read_only=True)
    for name in ("add_to_cart", "preview_order", "place_order", "cancel_order", "update_cart_budget"):
        with pytest.raises(ToolFailure) as refused:
            asyncio.run(client.call(None, name, {}))  # type: ignore[arg-type]
        assert refused.value.code == "READ_ONLY_TURN"


def _correct(case: Any) -> dict[str, Any]:
    """A provider that answers the case correctly, as the agent then normalizes it."""

    def pick(value: Any) -> Any:
        if not isinstance(value, set):
            return value
        return next((item for item in sorted(value, key=str) if item is not None), None)

    provider = {name: pick(value) for name, value in case.expected.items() if name != "more_spicy"}
    return _normalize_intent({"operation": "search", **provider}, case.request).model_dump()


@pytest.mark.parametrize("case", QUALIFICATION_CASES, ids=lambda case: case.name)
def test_assertions_accept_the_truth_and_reject_every_single_defect(case: Any) -> None:
    truth = _correct(case)
    assert check_intent(case.expected, truth) == []
    defects = {
        "query": "something else", "quantity": 42, "budget_inclusive": not truth["budget_inclusive"],
        "browse_only": not truth["browse_only"], "min_spice": 5, "max_spice": 0, "less_spicy": not truth["less_spicy"],
        "more_spicy": True, "quantity_operation": "set" if truth["quantity_operation"] != "set" else "add",
        "budget": 7, "recommendation_count": 9, "spicy": True,
    }
    for name, value in defects.items():
        failed = check_intent(case.expected, {**truth, name: value})
        assert any(failure.startswith(f"{name}:") for failure in failed), (name, failed)


# -- 6. provider telemetry ---------------------------------------------------


def _provider(monkeypatch: pytest.MonkeyPatch, replies: list[Any], retries: int = 1) -> OpenAICompatibleProvider:
    async def post(*_args: Any, **_kwargs: Any) -> Any:
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(request=httpx.Request("POST", "https://example.test"), **reply)

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    return OpenAICompatibleProvider(
        Settings(
            app_env="test", genie_provider="openai_compatible", genie_api_key="k",
            genie_api_base_url="https://example.test/v1", genie_provider_max_retries=retries,
        )
    )


def _reply(intent: dict[str, Any], usage: dict[str, Any] | None) -> dict[str, Any]:
    body = {"choices": [{"message": {"content": json.dumps(intent)}}], "usage": usage}
    return {"status_code": 200, "json": body}


USAGE = {"prompt_tokens": 10, "completion_tokens": 5, "completion_tokens_details": {"reasoning_tokens": 0}}


def test_null_flags_are_defaults_and_cost_no_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = {"operation": "add", "query": "upma", "spicy": None, "less_spicy": None, "allergens": None}
    provider = _provider(monkeypatch, [_reply(raw, USAGE)])
    intent = asyncio.run(provider.extract("a spicy upma without soy", {}))
    # Defaulting a null never discards what the user said.
    assert intent["spicy"] is True and intent["allergens"] == ["soy"]
    assert (provider.telemetry.request_count, provider.telemetry.repair_count) == (1, 0)
    assert provider.telemetry.null_defaulted_fields == ["allergens", "less_spicy", "spicy"]


def test_schema_repairs_network_retries_and_transport_failures_are_distinct(monkeypatch: pytest.MonkeyPatch) -> None:
    good, bad = {"operation": "add", "query": "upma"}, {"operation": "add", "query": "upma", "max_eta_minutes": "soon"}
    provider = _provider(monkeypatch, [_reply(bad, USAGE), _reply(good, USAGE)])
    asyncio.run(provider.extract("upma", {}))
    seen = provider.telemetry
    assert (seen.repair_count, seen.retry_count, seen.validation_failures) == (1, 0, 1)
    assert seen.validation_error_types == ["max_eta_minutes:int_type"]

    limited = {"status_code": 429, "headers": {"retry-after": "0"}}
    provider = _provider(monkeypatch, [limited, _reply(good, USAGE)])
    asyncio.run(provider.extract("upma", {}))
    seen = provider.telemetry
    assert (seen.repair_count, seen.retry_count, seen.validation_failures, seen.rate_limit_count) == (0, 1, 0, 1)

    provider = _provider(monkeypatch, [httpx.ConnectError("offline")])
    with pytest.raises(RuntimeError):
        asyncio.run(provider.extract("upma", {}))
    seen = provider.telemetry
    assert (seen.transport_failure_count, seen.validation_failures, seen.retry_count) == (1, 0, 0)


def test_unknown_reasoning_is_not_a_measured_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.nvidia_qualification_smoke import _reported

    measured, unknown = ProviderTelemetry(), ProviderTelemetry()
    measured.record_usage(USAGE)
    unknown.record_usage({"prompt_tokens": 10, "completion_tokens": 5})
    assert measured.reasoning_tokens_or_unknown == 0
    assert unknown.reasoning_tokens_or_unknown is None and unknown.output_tokens == 5
    measured.record_usage({"prompt_tokens": 1, "completion_tokens": 1})
    assert measured.reasoning_tokens_or_unknown is None  # a partial total is not the total

    before = {"reasoning_tokens": 40, "reasoning_unreported_count": 0}
    after = {"reasoning_tokens": 40, "reasoning_unreported_count": 1}
    assert _reported(after, before, "reasoning_tokens", "reasoning_unreported_count") is None
    assert _reported(before, before, "reasoning_tokens", "reasoning_unreported_count") == 0


def test_unreadable_success_body_counts_as_unreported_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider(monkeypatch, [{"status_code": 200, "text": "<html>"}, _reply({"operation": "add"}, USAGE)])
    asyncio.run(provider.extract("upma", {}))
    assert provider.telemetry.usage_unreported_count == 1


# -- 8. quota override -------------------------------------------------------


def test_override_needs_a_reason_and_never_claims_a_limit() -> None:
    assert not quota_policy({}).permitted
    for value in ("true", "1", "yes", "short"):
        with pytest.raises(ValueError, match="reason"):
            quota_policy({"EVAL_PROVIDER_ACCEPT_UNVERIFIED_QUOTA": value})
    policy = quota_policy({}, override_reason="Owner accepts unverified quota")
    assert policy.permitted and policy.basis == "operator_override"
    manifest = policy.as_manifest()
    assert manifest["provider_limit_observed"] is False and manifest["declared_source"] is None
    state = quota_readiness({}, override_reason=policy.override_reason)
    assert (state["status"], state["ready"]) == ("unobservable", None)


def test_override_can_slow_pacing_but_never_speed_it_up() -> None:
    reason = "Owner accepts unverified quota"
    assert quota_policy({}, override_reason=reason).pacing_rpm == UNVERIFIED_PACING_RPM
    assert quota_policy({"EVAL_PROVIDER_RPM_LIMIT": "500"}, override_reason=reason).pacing_rpm == UNVERIFIED_PACING_RPM
    assert quota_policy({"EVAL_PROVIDER_RPM_LIMIT": "6"}, override_reason=reason).pacing_rpm == 6
    declared = quota_policy({"EVAL_PROVIDER_RPM_LIMIT": "500", "EVAL_PROVIDER_QUOTA_SOURCE": "account page"})
    assert (declared.basis, declared.pacing_rpm) == ("declared", 500)
    assert worst_case_requests_per_turn(1) == 4 and worst_case_requests_per_turn(3) == 8


def test_override_permits_the_full_run_only_with_a_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("EVAL_PROVIDER_RPM_LIMIT", "EVAL_PROVIDER_QUOTA_SOURCE", "EVAL_PROVIDER_ACCEPT_UNVERIFIED_QUOTA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GENIE_PROVIDER", "openai_compatible")
    monkeypatch.setenv("GENIE_API_BASE_URL", "https://integrate.api.nvidia.com/v1")
    monkeypatch.setenv("NVIDIA_API_KEY", "k")
    command = ["--base-url", "http://127.0.0.1:1", "--all", "--browser"]
    with pytest.raises(EvaluationSafetyError, match="quota readiness"):
        asyncio.run(run(parser().parse_args(command)))
    accepted = parser().parse_args([*command, "--accept-unverified-quota", "Owner accepts unverified quota"])
    accepted.database_url = None
    # The next gate still applies: an override is about quota and nothing else.
    with pytest.raises(EvaluationSafetyError, match="isolated EVAL_DATABASE_URL"):
        asyncio.run(run(accepted))


def test_provider_429_cools_down_then_stops_the_run() -> None:
    quota = ProviderQuota(requests_per_minute=20)
    quota.record_turn(rate_limited=True, now=1000.0)
    assert 60 <= quota.pacing_delay(burst=4, now=1000.0) <= 61
    assert not quota.can_schedule(now=1030.0) and quota.can_schedule(now=1061.0)
    quota.record_turn(rate_limited=False)
    assert quota.consecutive_rate_limits == 0
    for _ in range(3):
        quota.record_turn(rate_limited=True, now=1000.0)
    assert not quota.can_schedule(now=9999.0)
    with pytest.raises(ProviderExhausted, match="429"):
        quota.reserve()


def test_smoke_verdict_names_the_accepted_risk() -> None:
    from scripts.nvidia_qualification_smoke import _verdict

    def sections(**quota: Any) -> dict[str, dict[str, object]]:
        return {"availability": {"failures": []}, "semantics": {"failures": []}, "quota": quota}

    accepted = {"operator_override": {"reason": "x"}}
    assert _verdict(sections(ready=None, **accepted)) == "accepted_unverified_quota"
    assert _verdict(sections(ready=None)) == "conditional"
    assert _verdict(sections(ready=False, **accepted)) == "blocked"  # an observed 429 still blocks


@pytest.mark.parametrize(
    ("text", "operation"),
    [
        ("Order a rajma bowl under INR 210", "add"),
        ("Please order me two masala dosas", "add"),
        ("Order the results by price for masala dosa", "search"),
        ("Order a masala dosa if it is under INR 90", "search"),
        ("Can you suggest a masala dosa? Don't order anything", "search"),
        ("Show me a masala dosa I could order", "search"),
        ("masala dosa under INR 200", "search"),
    ],
)
def test_direct_order_overrules_a_provider_search_only_when_unconditional(text: str, operation: str) -> None:
    provider = {"operation": "search", "dish_reference": "masala dosa", "browse_only": True}
    intent = _normalize_intent(provider, text).model_dump()
    assert intent["operation"] == operation
    assert intent["browse_only"] is (operation == "search")


def test_budget_boundary_is_not_claimed_without_a_budget() -> None:
    provider = {"operation": "search", "query": "prawn curry", "budget_inclusive": True}
    assert _normalize_intent(provider, "Look up a prawn curry").budget_inclusive is False
    assert _normalize_intent(provider, "Look up a prawn curry, at most INR 300").budget_inclusive is True


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("Find a rajma bowl", []),
        ("Find a rajma bowl in my hometown", ["city"]),
        ("Find a cheap rajma bowl", ["budget"]),
        ("Find a rajma bowl that comes quickly", ["max_eta_minutes"]),
    ],
)
def test_filters_nobody_raised_are_not_ambiguities(text: str, kept: list[str]) -> None:
    optional = ["budget", "city", "cuisine", "max_eta_minutes", "recommendation_count"]
    provider = {"operation": "search", "query": "rajma bowl", "unresolved_fields": [*optional, "allergens", "diet"]}
    # Safety-relevant uncertainty always survives.
    assert _normalize_intent(provider, text).unresolved_fields == sorted([*kept, "allergens", "diet"])
    by_cuisine = {"operation": "search", "cuisine": "Chinese", "unresolved_fields": ["city", "cuisine"]}
    assert _normalize_intent(by_cuisine, "Find me a Chinese lunch").unresolved_fields == []
    vague = {"operation": "search", "unresolved_fields": ["cuisine"]}
    assert "cuisine" in _normalize_intent(vague, "Find me something").unresolved_fields


@pytest.mark.parametrize(
    ("text", "conflict"),
    [
        ("something gluten-free for dinner", False),
        ("a gluten free dosa", False),
        ("a snack free from gluten", False),
        ("no gluten please", False),
        ("a gluten free roll with extra gluten", True),
        ("wheat paratha, gluten free", True),  # still names a gluten ingredient
        ("a gluten bun, free delivery", True),
        ("a gluten bun", True),
    ],
)
def test_an_allergen_free_request_is_not_a_request_for_the_allergen(text: str, conflict: bool) -> None:
    from backend.genie_agent import _explicit_policy_conflict

    result = _explicit_policy_conflict(text, {}, {"diet": "nonveg", "allergens": ["gluten"]})
    assert (result is not None) is conflict
