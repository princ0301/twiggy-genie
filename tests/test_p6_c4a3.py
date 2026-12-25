"""P6-C4A.3 regressions: intent grounding, quota evidence, usage and approvals.

Requests here are deliberately different from the live qualification requests
and the audited benchmark wording.
"""

from __future__ import annotations

import argparse
import asyncio
import os
from typing import Any
from uuid import uuid4

import httpx
import pytest

import backend.commerce as commerce
from backend.auth import Principal
from backend.config import Settings
from backend.genie_agent import (
    GenieAgent,
    OpenAICompatibleProvider,
    ProviderTelemetry,
    _normalize_intent,
    _user_context,
    parse_provider_usage,
)
from backend.models import AuthSession, Dish, Order, Profile
from backend.schemas import CartItemInput
from evals.intent_assertions import QUALIFICATION_CASES, check_intent
from evals.persistence import APPROVAL_CHECKS, approval_violations
from evals.provider import ProviderQuota, live_provider_identity, quota_readiness
from evals.run import _known_total, run
from evals.transport import EvaluationSafetyError
from tests.test_p3_commerce_service import _database


def normalize(text: str, **provider: Any) -> dict[str, Any]:
    return _normalize_intent({"operation": "search", **provider}, text).model_dump()


@pytest.mark.parametrize(
    ("text", "provider", "expected"),
    [
        ("Would you kindly suggest some low-spice dal makhani?", "dal makhani", "dal makhani"),
        ("Hey, craving a Jain-friendly pav bhaji tonight", "Jain-friendly pav bhaji", "pav bhaji"),
        ("Get me 4 rava upmas for the team", "rava upma", "rava upma"),
        ("Can you find gluten-free lemon rice in Delhi please", "lemon rice gluten-free Delhi", "lemon rice"),
        # A shortened provider span must regain the user's own specifics.
        ("I'd love a mysore masala dosa", "dosa", "mysore masala dosa"),
        # Invented or missing references fall back to the user's words.
        ("Bring me chole bhature, no peanuts", "butter chicken", "chole bhature"),
        ("Order rogan josh below Rs. 700", None, "rogan josh"),
        ("show me healthy food", "healthy", None),
        ("vegetarian food, soy free", None, None),
        ("find lemon rice dairy free", "lemon rice", "lemon rice"),
    ],
)
def test_dish_reference_is_the_users_dish_and_nothing_else(text: str, provider: Any, expected: Any) -> None:
    intent = normalize(text, query=provider)
    assert intent["dish_reference"] == expected
    assert intent["query"] == expected


@pytest.mark.parametrize(
    ("text", "budget", "inclusive"),
    [
        ("vada pav under INR 250", 249, False),
        ("vada pav less than Rs. 1,250", 1249, False),
        ("vada pav below \u20b91,00,000", 99999, False),
        ("vada pav for at most 300 rupees", 300, True),
        ("vada pav, no more than INR 300", 300, True),
        ("vada pav up to 300", 300, True),
        ("vada pav, budget 300", 300, True),
        ("vada pav under 30 minutes", None, False),
        ("vada pav over INR 300", None, False),
    ],
)
def test_budget_wording_currency_and_grouping(text: str, budget: int | None, inclusive: bool) -> None:
    intent = normalize(text)
    assert (intent["budget"], intent["budget_inclusive"]) == (budget, inclusive)


def test_strict_budget_overrides_an_inclusive_provider_reading() -> None:
    intent = normalize("medu vada under INR 200", query="medu vada", budget=200, budget_inclusive=True)
    assert intent["budget"] == 199 and intent["budget_inclusive"] is False


@pytest.mark.parametrize(
    ("text", "allergens"),
    [
        ("idli, exclude shellfish", ["shellfish"]),
        ("idli that is dairy-free and gluten free", ["dairy", "gluten"]),
        ("idli without peanuts, soy or egg under 300", ["egg", "peanut", "soy"]),
        ("idli please, I have a tree nut allergy", ["tree_nut"]),
        ("idli, allergic to nuts and dairy", ["dairy", "tree_nut"]),
        ("no peanuts, egg biryani please", ["peanut"]),
        ("egg biryani please", []),
    ],
)
def test_allergen_exclusions_are_read_from_user_text(text: str, allergens: list[str]) -> None:
    assert normalize(text)["allergens"] == allergens


def test_text_never_removes_a_provider_allergen() -> None:
    assert normalize("idli, no soy", allergens=["dairy"])["allergens"] == ["dairy", "soy"]
    for text in ("idli, I can\u2019t have milk", "idli, I'm lactose intolerant", "idli, cheese makes me react badly"):
        assert normalize(text, allergens=["dairy"])["allergens"] == ["dairy"]


def test_allergens_nobody_mentioned_are_not_applied() -> None:
    everything = ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"]
    assert normalize("a mild kadai paneer", allergens=everything)["allergens"] == []


def test_constraints_stated_in_an_earlier_turn_still_ground_inferences() -> None:
    provider = {"operation": "add", "query": "thali", "allergens": ["tree_nut"], "diet": "veg", "cuisine": "Chinese"}
    earlier = "I'm allergic to nuts . I am vegetarian . something Chinese"
    kept = _normalize_intent(provider, "a thali please", context=earlier)
    assert (kept.allergens, kept.diet, kept.cuisine) == (["tree_nut"], "veg", "chinese")
    state = {"history": [{"role": "user", "content": "no nuts"}, {"role": "assistant", "content": "allergic?"}]}
    assert _user_context(state) == "no nuts"


@pytest.mark.parametrize(
    ("text", "proposed", "expected"),
    [
        ("mutton biryani please", "nonveg", None),
        ("any non-veg food is fine", "nonveg", "nonveg"),
        ("a vegetarian thali", None, "veg"),
        ("a vegetarian thali", "nonveg", "veg"),
        ("jain dal makhani", "veg", "jain"),
        # Inferred restrictions fail safe; inferred permissions do not survive.
        ("nothing with meat please", "veg", "veg"),
        ("I don\u2019t eat eggs or fish", "veg", "veg"),
        # A guess from the dish alone would stick to the cart.
        ("shahi paneer please", "veg", None),
    ],
)
def test_diet_inference_can_only_restrict(text: str, proposed: Any, expected: Any) -> None:
    assert normalize(text, diet=proposed)["diet"] == expected


@pytest.mark.parametrize(
    ("text", "proposed", "expected"),
    [
        ("pani puri in Mumbai", "street_food", None),
        ("some North Indian food", "north_indian", "north indian"),
        ("a dessert please", "Desserts", "desserts"),
        ("thai curry", "Thai", "Thai"),
    ],
)
def test_cuisine_filter_requires_user_wording(text: str, proposed: str, expected: Any) -> None:
    assert normalize(text, cuisine=proposed)["cuisine"] == expected


def test_restaurant_name_ends_at_punctuation() -> None:
    intent = normalize("get medu vada from Tiffin Corner 12, whichever is freshest", query="medu vada")
    assert intent["restaurant_reference"] == "Tiffin Corner 12"
    assert intent["dish_reference"] == "medu vada"
    for text in ("medu vada, at most 200 rupees, no soy", "medu vada at home, please", "medu vada from 7pm, mild"):
        assert normalize(text, query="medu vada")["restaurant_reference"] is None


def test_city_is_a_location_not_part_of_a_name() -> None:
    assert normalize("jeera rice in Bangalore")["city"] == "Bengaluru"
    assert normalize("Hyderabadi chicken biryani")["city"] is None
    assert normalize("jeera rice from Delhi Darbar")["city"] is None
    assert normalize("jeera rice", city="Mumbai")["city"] is None


def test_option_count_is_not_a_cart_quantity_and_never_mutates() -> None:
    options = normalize("get two paneer biryani options", operation="add", query="paneer biryani", quantity=2)
    assert (options["operation"], options["recommendation_count"], options["quantity"]) == ("search", 2, None)
    both = normalize("suggest 3 thali choices for 2", query="thali", quantity=3)
    assert (both["recommendation_count"], both["quantity"]) == (3, 2)
    cart = normalize("add two dabeli", operation="add", query="dabeli")
    assert (cart["operation"], cart["recommendation_count"], cart["quantity"]) == ("add", None, 2)
    advice = normalize("Please recommend a good rasmalai", operation="add", query="rasmalai")
    assert advice["operation"] == "search"


def test_spice_bounds_come_from_the_user() -> None:
    assert normalize("mild prawn curry", max_spice=5)["max_spice"] == 2
    assert normalize("prawn curry, not too hot", max_spice=1)["max_spice"] == 3
    assert normalize("prawn curry", max_spice=1, min_spice=1)["max_spice"] is None
    assert normalize("a spicy prawn curry")["spicy"] is True


def test_missing_restaurant_is_not_an_ambiguity_but_real_ones_survive() -> None:
    clear = normalize("pani puri please", query="pani puri", unresolved_fields=["restaurant"])
    assert clear["unresolved_fields"] == []
    vague = normalize("that one again", unresolved_fields=["dish_reference"], operation="set_quantity")
    assert vague["unresolved_fields"] == ["dish_reference"]


def test_normalization_is_idempotent() -> None:
    for case in QUALIFICATION_CASES:
        once = _normalize_intent({"operation": "search"}, case.request).model_dump()
        assert _normalize_intent(once, case.request).model_dump() == once


def test_independent_assertions_reject_the_original_defects() -> None:
    case = QUALIFICATION_CASES[2]
    original = {
        "operation": "search", "dish_reference": "Suggest egg fried rice", "cuisine": "south_indian",
        "diet": "nonveg", "allergens": ["shellfish"], "budget": 900, "quantity": 2, "spicy": False,
        "unresolved_fields": [], "query": "Suggest egg fried rice", "budget_inclusive": False,
        "less_spicy": False, "more_spicy": False, "quantity_operation": None, "browse_only": True,
    }
    failed = {failure.split(":")[0] for failure in check_intent(case.expected, original)}
    assert failed == {
        "dish_reference", "query", "cuisine", "diet", "budget", "quantity", "recommendation_count", "city",
    }


# -- agent behaviour ---------------------------------------------------------


class _Session:
    calls: list[tuple[str, dict[str, Any]]] = []

    def __init__(self, *_args: Any) -> None:
        pass

    async def __aenter__(self) -> Any:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        return None

    async def initialize(self) -> None:
        return None

    async def list_tools(self) -> Any:
        names = (
            "search_restaurants get_menu search_dishes add_to_cart view_cart preview_order place_order "
            "track_order cancel_order update_cart_budget revise_cart_constraints"
        ).split()
        return argparse.Namespace(tools=[argparse.Namespace(name=name) for name in names])

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        items = [{"dish": {"id": f"D{i}", "name": f"Dish {i}"}} for i in range(8)] if name == "search_dishes" else []
        return argparse.Namespace(structuredContent={"items": items, "version": 1}, isError=False)


class _Stream:
    async def __aenter__(self) -> Any:
        return None, None, None

    async def __aexit__(self, *_args: Any) -> None:
        return None


def _agent_turn(monkeypatch: pytest.MonkeyPatch, text: str, intent: dict[str, Any], active: dict[str, Any]) -> Any:
    _Session.calls = []
    monkeypatch.setattr("backend.genie_agent.streamable_http_client", lambda *_a, **_k: _Stream())
    monkeypatch.setattr("backend.genie_agent.ClientSession", _Session)
    agent = GenieAgent(
        Settings(app_env="test", genie_provider="deterministic"),
        token="t",
        profile={"user_id": "u", "diet": "nonveg", "allergens": [], "city": "Pune"},
        checkpoint={"active_constraints": active},
        emit=lambda *_: None,
    )

    async def extract(_text: str, _state: Any) -> dict[str, Any]:
        return intent

    agent.provider.extract = extract
    result = asyncio.run(agent.run(thread_id="t", turn_sequence=1, text=text, request_id="r", history=[]))
    return result, _Session.calls


def test_search_applies_mild_bound_and_requested_option_count(monkeypatch: pytest.MonkeyPatch) -> None:
    result, calls = _agent_turn(
        monkeypatch, "suggest 2 mild kadai paneer options", {"operation": "add", "query": "kadai paneer"}, {}
    )
    assert [name for name, _ in calls] == ["search_dishes"]
    assert calls[0][1]["filters"]["query"] == "kadai paneer"
    assert calls[0][1]["filters"]["constraints"]["max_spice"] == 2
    shown = next(event for event in result["events"] if event["kind"] == "assistant_recommendation")
    assert len(shown["data"]["items"]) == 2


def test_refusal_names_the_cuisine_the_user_asked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    async def nothing(self: Any, name: str, arguments: dict[str, Any]) -> Any:
        return argparse.Namespace(structuredContent={"items": [], "cart_version": 1}, isError=False)

    monkeypatch.setattr(_Session, "call_tool", nothing)
    result, _ = _agent_turn(monkeypatch, "get me seafood", {"operation": "add", "cuisine": "Seafood"}, {})
    assert "seafood" in result["result_text"]


def test_other_city_is_explained_instead_of_silently_searching_home(monkeypatch: pytest.MonkeyPatch) -> None:
    result, calls = _agent_turn(monkeypatch, "find poha in Chennai", {"operation": "search", "query": "poha"}, {})
    assert calls == []
    assert "Pune" in result["result_text"] and "Chennai" in result["result_text"]


def test_later_turn_cannot_relax_an_active_diet(monkeypatch: pytest.MonkeyPatch) -> None:
    _, calls = _agent_turn(
        monkeypatch, "find non-veg biryani", {"operation": "search", "query": "biryani"}, {"diet": "jain"}
    )
    assert calls[0][1]["filters"]["constraints"]["diet"] == "jain"


def test_conflicting_spice_levels_ask_instead_of_guessing(monkeypatch: pytest.MonkeyPatch) -> None:
    result, calls = _agent_turn(
        monkeypatch, "find mild biryani", {"operation": "search", "query": "biryani"}, {"min_spice": 4}
    )
    assert calls == [] and "conflicts" in result["result_text"]


# -- usage and quota ---------------------------------------------------------


def test_usage_keeps_unknown_unknown_and_reasoning_a_subset() -> None:
    assert parse_provider_usage(None) == {"input_tokens": None, "output_tokens": None, "reasoning_tokens": None}
    telemetry = ProviderTelemetry()
    telemetry.record_usage(
        {"prompt_tokens": 10, "completion_tokens": 50, "completion_tokens_details": {"reasoning_tokens": 40}}
    )
    assert (telemetry.input_tokens, telemetry.output_tokens, telemetry.reasoning_tokens) == (10, 50, 40)
    telemetry.record_usage({})
    assert telemetry.output_tokens == 50 and telemetry.usage_unreported_count == 1


def test_network_failure_reports_unknown_not_zero_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(*_args: Any, **_kwargs: Any) -> Any:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx.AsyncClient, "post", fail)
    provider = OpenAICompatibleProvider(
        Settings(app_env="test", genie_provider="openai_compatible", genie_api_key="k",
                 genie_api_base_url="https://example.test/v1")
    )
    with pytest.raises(RuntimeError) as failure:
        asyncio.run(provider.extract("idli", {}))
    assert failure.value.telemetry["output_tokens"] is None
    assert failure.value.telemetry["usage_unreported_count"] == 1


def test_evaluation_totals_do_not_turn_unknown_into_zero() -> None:
    assert _known_total([{"input_tokens": 3}, {"input_tokens": 4}], "input_tokens") == 7
    assert _known_total([{"input_tokens": 3}, {"input_tokens": None}], "input_tokens") is None
    assert _known_total([{"input_tokens": 3, "usage_unreported_count": 1}], "input_tokens") is None
    quota = ProviderQuota()
    quota.record_usage(input_tokens=None, output_tokens=None)
    assert quota.tokens_used == 0 and quota.unknown_usage_count == 1


def test_stream_usage_uses_the_final_cumulative_chunk() -> None:
    from scripts.nvidia_qualification_smoke import _stream_usage

    raw = (
        b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":1}}\n\n'
        b'data: {"choices":[],"usage":{"prompt_tokens":5,"completion_tokens":9}}\n\ndata: [DONE]\n\n'
    )
    assert _stream_usage(raw) == {"input_tokens": 5, "output_tokens": 9, "reasoning_tokens": None}
    assert _stream_usage(b'data: {"choices":[]}\n\n')["output_tokens"] is None


def test_missing_quota_headers_are_unobservable_not_unlimited() -> None:
    assert quota_readiness({}) == {"status": "unobservable", "ready": None, "headers": {}}
    assert quota_readiness({}, declared_rpm=40)["status"] == "unobservable"  # a limit needs a source
    declared = quota_readiness({}, declared_rpm=40, declared_source="account page")
    assert (declared["status"], declared["ready"]) == ("declared", True)
    assert quota_readiness({}, declared_rpm=1, declared_source="account page")["ready"] is False
    exhausted = quota_readiness({"X-RateLimit-Remaining-Requests": "0"}, declared_rpm=40, declared_source="x")
    assert (exhausted["status"], exhausted["ready"]) == ("observed", False)


def test_qualification_verdict_separates_quota_from_semantics() -> None:
    from scripts.nvidia_qualification_smoke import _verdict

    def sections(semantic: list[str], ready: bool | None) -> dict[str, dict[str, object]]:
        return {"availability": {"failures": []}, "semantics": {"failures": semantic}, "quota": {"ready": ready}}

    assert _verdict(sections([], None)) == "conditional"
    assert _verdict(sections([], True)) == "passed"
    assert _verdict(sections([], False)) == "blocked"
    assert _verdict(sections(["diet"], True)) == "blocked"


def test_declared_rpm_paces_requests() -> None:
    quota = ProviderQuota(requests_per_minute=10, recent_requests=[(100.0, 4), (110.0, 4)])
    assert quota.pacing_delay(burst=4, now=120.0) == 40.0
    assert quota.pacing_delay(burst=4, now=161.0) == 0.0
    assert ProviderQuota().pacing_delay(burst=4) == 0.0


def test_live_runner_uses_the_credential_and_model_of_the_real_endpoint() -> None:
    nvidia = {"GENIE_API_BASE_URL": "https://integrate.api.nvidia.com/v1", "GENIE_MODEL": "a", "NVIDIA_MODEL": "b"}
    assert live_provider_identity(nvidia) == ("NVIDIA_API_KEY", "b")
    groq = {"GENIE_API_BASE_URL": "https://api.groq.com/openai/v1", "GENIE_MODEL": "a", "NVIDIA_MODEL": "b"}
    assert live_provider_identity(groq) == ("GENIE_API_KEY", "a")


def test_full_live_run_is_refused_without_declared_quota(monkeypatch: pytest.MonkeyPatch) -> None:
    from evals.run import parser

    monkeypatch.setenv("GENIE_PROVIDER", "openai_compatible")
    monkeypatch.setenv("GENIE_API_BASE_URL", "https://integrate.api.nvidia.com/v1")
    monkeypatch.setenv("NVIDIA_API_KEY", "k")
    monkeypatch.delenv("EVAL_PROVIDER_RPM_LIMIT", raising=False)
    args = parser().parse_args(["--base-url", "http://127.0.0.1:1", "--all", "--browser"])
    with pytest.raises(EvaluationSafetyError, match="quota readiness"):
        asyncio.run(run(args))


# -- approved checkout -------------------------------------------------------


def _approved_order(**changes: Any) -> dict[str, Any]:
    evidence = {
        "channel": "genie", "consumed": True, "revoked": False, "stages": ["high", "normal"],
        **dict.fromkeys(APPROVAL_CHECKS, True),
        "approved_total": 2400, "approved_items": [["D1", 2]],
    }
    return {
        "total": 2400,
        "items": [{"dish_id": "D1", "quantity": 2}],
        "approved_constraints": {},
        "approval_evidence": {**evidence, **changes},
    }


def test_approval_evidence_must_match_the_placed_order_exactly() -> None:
    assert approval_violations(_approved_order(), "o") == []
    assert approval_violations({"total": 1, "items": []}, "o") == ["o_approval_evidence_missing"]
    for change, code in (
        ({"stages": ["normal"]}, "o_high_approval_missing"),
        ({"consumed": False}, "o_confirmation_not_consumed"),
        *(({name: value}, f"o_approval_{name}_violation") for name in APPROVAL_CHECKS for value in (False, None)),
        ({"approved_total": 100}, "o_approved_total_mismatch"),
        ({"approved_items": [["D1", 1]]}, "o_approved_items_mismatch"),
    ):
        assert approval_violations(_approved_order(**change), "o") == [code]


@pytest.mark.parametrize("stages", [(), ("normal",), ("normal", "high")])
def test_genie_high_value_order_places_only_after_both_browser_approvals(
    monkeypatch: pytest.MonkeyPatch, stages: tuple[str, ...]
) -> None:
    engine, db, user, connection, paths = _database()
    try:
        profile, dish = db.get(Profile, user.id), db.get(Dish, "D0001")
        assert profile is not None and dish is not None
        profile.default_budget, dish.price = None, 2101
        browser_id, genie_id = uuid4(), uuid4()
        expires = commerce.datetime.now(commerce.UTC) + commerce.timedelta(hours=1)
        for session_id, parent in ((browser_id, None), (genie_id, browser_id)):
            db.add(
                AuthSession(
                    id=session_id, user_id=user.id, parent_session_id=parent, jti_digest=session_id.hex * 2,
                    channel="genie" if parent else "member", audience="test",
                    scopes="mcp" if parent else "api", expires_at=expires,
                )
            )
            db.flush()
        db.commit()

        def principal(session_id: Any, channel: str, scope: str) -> Principal:
            return Principal(user_id=user.id, session_id=session_id, jti=str(session_id), channel=channel,
                             scopes=frozenset({scope}), auth_method="bearer")

        browser, genie = principal(browser_id, "member", "api"), principal(genie_id, "genie", "mcp")
        cart = commerce.mutate_cart(db, user.id, CartItemInput(dish_id="D0001", quantity=1, expected_version=1))
        with monkeypatch.context() as patch:  # the turn fence has its own PostgreSQL tests
            patch.setattr(commerce, "assert_atomic_execution_fence", lambda *_a, **_k: None)
            token = commerce.preview_order(db, genie, expected_version=cart["version"])["confirmation_id"]

        for stage in stages:
            nonce = commerce.issue_genie_approval_action(db, browser, token, stage)["action_nonce"]
            commerce.approve_genie_confirmation(db, browser, token, stage, nonce)
        if stages != ("normal", "high"):
            with pytest.raises(commerce.DomainError) as denied:
                commerce.place_order(db, genie, token, request_id="genie-high")
            assert denied.value.code == "FORBIDDEN"
            assert "high_value_ack" not in (denied.value.details or {})
            assert db.query(Order).count() == 0
            return
        order = commerce.place_order(db, genie, token, request_id="genie-high")
        assert order["status"] == "PLACED"
        db.commit()
        replay = commerce.place_order(db, genie, token, request_id="genie-high")
        assert replay["order_id"] == order["order_id"] and db.query(Order).count() == 1
    finally:
        db.close()
        connection.close()
        engine.dispose()
        for path in paths:
            os.unlink(path)
