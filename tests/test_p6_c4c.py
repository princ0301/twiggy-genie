"""P6-C4C regressions: model output that misreads a request must not misdirect the agent.

Every provider answer below is a plausible *wrong* reading. Requests are
paraphrases; none is taken from the benchmark.
"""

from __future__ import annotations

import argparse
from typing import Any

import pytest

from backend.genie_agent import (
    _catalogue_query,
    _clarifying_question,
    _is_read_only_request,
    _normalize_intent,
    _text_allergens,
)
from tests.test_p6_c4a3 import _agent_turn, _Session


def normalize(text: str, operation: str = "search", **provider: Any) -> dict[str, Any]:
    return _normalize_intent({"operation": operation, **provider}, text).model_dump()


def _turn(
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    provider: dict[str, Any],
    *,
    found: bool = True,
    cart: list[dict[str, Any]] | None = None,
) -> tuple[str, list[tuple[str, dict[str, Any]]]]:
    async def call_tool(self: Any, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        # Like the real catalogue, never return a dish that does not match the search.
        dish = {"id": "D9", "name": f"Test Dish {(arguments.get('filters') or {}).get('query') or ''}".strip()}
        payload: dict[str, Any] = {"items": cart or [], "version": 7}
        if name == "search_dishes":
            payload = {"items": [{"dish": dish}] if found else [], "cart_version": 7}
        elif name == "search_restaurants":
            payload = {"items": [{"id": "R9", "name": "Test Restaurant"}] if found else []}
        elif name == "add_to_cart":
            payload = {"items": [{"dish_id": "D9", "name": "Test Dish", "quantity": arguments.get("quantity")}]}
        return argparse.Namespace(structuredContent=payload, isError=False)

    monkeypatch.setattr(_Session, "call_tool", call_tool)
    result, calls = _agent_turn(monkeypatch, text, {"operation": "search", **provider}, {})
    return result["result_text"], calls


def _names(calls: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [name for name, _ in calls]


# -- 1. excluded ingredients -------------------------------------------------


@pytest.mark.parametrize(
    ("text", "proposed", "dish", "allergens"),
    [
        ("a filling supper without gluten", "gluten", None, ["gluten"]),
        ("a filling supper without gluten", "filling supper without gluten", None, ["gluten"]),
        ("lunch, but no soy or egg", "soy", None, ["egg", "soy"]),
        ("lunch, but no soy or egg", "egg", None, ["egg", "soy"]),
        ("breakfast with no dairy products", "dairy products", None, ["dairy"]),
        ("I'm allergic to tree nuts, find a snack", "tree nuts", None, ["tree_nut"]),
        ("I can\u2019t have gluten, what about pav bhaji", "gluten", "pav bhaji", ["gluten"]),
        ("noodles but skip the garlic", "garlic", "noodles", []),
        ("don't want mushroom, give me khichdi", "mushroom", "khichdi", []),
        ("onion free uttapam", "onion", "uttapam", []),
        ("not dosa, idli please", "dosa", "idli", []),
        # The exclusion ends where the dish begins.
        ("no onion masala dosa", "masala dosa", "masala dosa", []),
        ("no peanuts, egg fried rice", "egg fried rice", "egg fried rice", ["peanut"]),
        ("no peanuts egg fried rice", "egg fried rice", "egg fried rice", ["peanut"]),
        # An ingredient that is wanted is still a dish.
        ("egg curry, no soy", "egg curry", "egg curry", ["soy"]),
        ("paneer without onion", "paneer", "paneer", []),
        ("no problem, get me a dosa", "dosa", "dosa", []),
    ],
)
def test_an_excluded_ingredient_is_never_the_dish(
    text: str, proposed: str, dish: str | None, allergens: list[str]
) -> None:
    intent = normalize(text, query=proposed, dish_reference=proposed)
    assert intent["dish_reference"] == intent["query"] == dish
    assert intent["allergens"] == allergens


def test_a_provider_allergen_is_not_also_the_dish() -> None:
    intent = normalize("peanuts make me sick, find a snack", query="peanuts", allergens=["peanut"])
    assert (intent["dish_reference"], intent["allergens"]) == (None, ["peanut"])


@pytest.mark.parametrize("words", ["can't have", "cannot eat", "don't eat", "do not want", "won't eat", "never eat"])
def test_refusing_an_allergen_in_any_words_excludes_it(words: str) -> None:
    assert _text_allergens(f"I {words} eggs") == ["egg"]


# -- 2. diet is not a cuisine ------------------------------------------------


@pytest.mark.parametrize(
    ("text", "proposed", "cuisine", "diet"),
    [
        ("jain dinner ideas", "jain", None, "jain"),
        ("Vegetarian meals, soy free", "Vegetarian", None, "veg"),
        ("spicy food", "spicy", None, None),
        ("snacks without gluten", "gluten", None, None),
        ("jain chinese tonight", "jain", "chinese", "jain"),
        ("korean food", "korean", "korean", None),
    ],
)
def test_a_diet_or_description_is_never_a_cuisine(text: str, proposed: str, cuisine: Any, diet: Any) -> None:
    intent = normalize(text, cuisine=proposed)
    assert (intent["cuisine"], intent["diet"]) == (cuisine, diet)


def test_a_cuisine_phrase_does_not_leave_half_a_dish_behind() -> None:
    intent = normalize("street food, no egg")
    assert (intent["cuisine"], intent["dish_reference"]) == ("street food", None)


# -- 3. discovery ------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "provider"),
    [
        ("jain meals, soy free", {"cuisine": "jain", "restaurant_reference": "jain meals"}),
        ("a vegetarian supper below 280", {}),
        ("some desserts below 180", {"operation": "add"}),
        ("some desserts below 180", {"operation": "clarify", "unresolved_fields": ["query", "dish_reference"]}),
        ("I want something fiery below 280", {"operation": "add"}),
        ("south indian breakfast", {"operation": "clarify", "unresolved_fields": ["cuisine", "query"]}),
    ],
)
def test_describing_food_shows_dishes_and_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, text: str, provider: dict[str, Any]
) -> None:
    reply, calls = _turn(monkeypatch, text, provider)
    assert _names(calls) == ["search_dishes"] and "Test Dish" in reply


@pytest.mark.parametrize(
    "text", ["show me jain restaurants", "where can I eat south indian", "any dessert places below 200?"]
)
def test_restaurants_are_listed_when_restaurants_are_asked_for(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    reply, calls = _turn(monkeypatch, text, {})
    assert _names(calls) == ["search_restaurants"] and "Test Restaurant" in reply


def test_discovery_keeps_every_stated_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    _, calls = _turn(monkeypatch, "jain meals below 280 within 35 minutes, not too spicy, no soy", {"query": "soy"})
    [(name, arguments)] = calls
    assert name == "search_dishes" and arguments["filters"]["query"] is None
    assert arguments["filters"]["constraints"] == {
        "diet": "jain", "exclude_allergens": ["soy"], "max_total": 279, "max_eta_minutes": 35, "max_spice": 3,
    }


# -- 4. orders ---------------------------------------------------------------


@pytest.mark.parametrize("operation", ["search", "clarify"])
@pytest.mark.parametrize(
    ("text", "dish", "quantity"),
    [
        ("lemon rice for three", "lemon rice", 3),
        ("2 lemon rice, not spicy", "lemon rice", 2),
        ("lemon rice x4", "lemon rice", 4),
        ("three plates of lemon rice please", "lemon rice", 3),
        ("Could you get me a lemon rice", "lemon rice", None),
        ("order lemon rice", "lemon rice", None),
        ("send us some lemon rice", "lemon rice", None),
        ("get me something vegetarian for dinner", None, None),
        ("buy a dessert under 200", None, None),
    ],
)
def test_an_instruction_to_order_outranks_a_provider_that_only_searched(
    text: str, dish: Any, quantity: Any, operation: str
) -> None:
    intent = normalize(text, operation, query=dish, browse_only=True)
    assert (intent["operation"], intent["quantity_operation"], intent["browse_only"]) == ("add", "add", False)
    assert (intent["dish_reference"], intent["quantity"]) == (dish, quantity)


@pytest.mark.parametrize("operation", ["search", "clarify"])
@pytest.mark.parametrize(
    "text",
    [
        "show me lemon rice for two",
        "is there lemon rice for two?",
        "how about lemon rice for two",
        "looking for lemon rice for two",
        "places with lemon rice for two",
        "lemon rice options for two",
        "2 lemon rice options",
        "can you recommend lemon rice for two",
        "I had lemon rice for two yesterday",
        "don't order lemon rice for two",
        "lemon rice for two if it is under 200",
        "lemon rice recipe for two",
        "the lemon rice for two was great",
        "get me the price of a lemon rice",
        "get me a list of lemon rice dishes",
        "lemon rice",
        "lemon rice under 200",
    ],
)
def test_anything_short_of_an_instruction_never_reaches_the_cart(
    monkeypatch: pytest.MonkeyPatch, text: str, operation: str
) -> None:
    provider = {"operation": operation, "query": "lemon rice", "quantity": 2}
    assert normalize(text, **provider)["operation"] == "search"
    _, calls = _turn(monkeypatch, text, provider)
    assert "add_to_cart" not in _names(calls)


def test_a_suggestion_count_never_becomes_a_cart_quantity() -> None:
    for text in ("get me 4 lemon rice options", "4 lemon rice suggestions", "top 4 lemon rice"):
        intent = normalize(text, "add", query="lemon rice", quantity=4)
        assert (intent["operation"], intent["quantity"], intent["recommendation_count"]) == ("search", None, 4)
        assert _is_read_only_request(text)


def test_portions_and_limits_reach_the_search_and_the_cart(monkeypatch: pytest.MonkeyPatch) -> None:
    _, calls = _turn(monkeypatch, "lemon rice for three, below 700, no egg", {"query": "lemon rice"})
    search = next(arguments for name, arguments in calls if name == "search_dishes")
    added = next(arguments for name, arguments in calls if name == "add_to_cart")
    limits = {"exclude_allergens": ["egg"], "max_total": 699}
    assert (search["quantity"], search["filters"]["constraints"]) == (3, limits)
    assert (added["quantity"], added["operation"], added["constraints"]) == (3, "add", limits)


def test_a_broad_order_takes_the_top_match_without_reading_every_page(monkeypatch: pytest.MonkeyPatch) -> None:
    async def call_tool(self: Any, name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((name, arguments))
        number = len(self.calls)
        page = {"items": [{"dish": {"id": f"D{number}", "name": "Dish"}}], "next_cursor": f"c{number}"}
        payload = page if name == "search_dishes" else {"items": []}
        return argparse.Namespace(structuredContent=payload, isError=False)

    monkeypatch.setattr(_Session, "call_tool", call_tool)
    _, calls = _agent_turn(monkeypatch, "get me something vegetarian", {"operation": "search"}, {})
    assert _names(calls) == ["search_dishes", "add_to_cart"] and calls[1][1]["dish_id"] == "D1"


@pytest.mark.parametrize(
    ("text", "quantity"), [("set the quantity to three", 3), ("remove one", 1), ("one more please", 1)]
)
def test_an_explicit_count_change_needs_no_dish_name(
    monkeypatch: pytest.MonkeyPatch, text: str, quantity: int
) -> None:
    noise = ["allergens", "budget_inclusive", "diet", "dish_reference", "evidence", "restaurant_reference"]
    provider = {"operation": "clarify", "unresolved_fields": noise}
    line = {"dish_id": "D1", "name": "Rava Upma", "quantity": 2, "spice_level": 1}
    _, calls = _turn(monkeypatch, text, provider, cart=[line])
    [change] = [arguments for name, arguments in calls if name == "add_to_cart"]
    assert change["dish_id"] == "D1" and change["quantity"] == quantity
    # Two lines and no dish named: ask, never pick one.
    reply, calls = _turn(monkeypatch, text, provider, cart=[line, {**line, "dish_id": "D2", "name": "Pav Bhaji"}])
    assert "add_to_cart" not in _names(calls) and reply.endswith("?")


def test_a_new_exclusion_in_an_edit_still_counts_as_uncertain() -> None:
    intent = normalize("set it to 3, and I react to something", "clarify", unresolved_fields=["allergens"])
    assert intent["unresolved_fields"] == ["allergens"]


# -- 5. checkout wording -----------------------------------------------------


@pytest.mark.parametrize(
    "text", ["checkout", "Check out please", "ok, let\u2019s check out", "proceed to checkout now", "place my order"]
)
def test_checkout_is_recognised_whatever_the_provider_says(text: str) -> None:
    intent = normalize(text, "clarify", unresolved_fields=["restaurant_reference"], budget=5, cuisine="chinese")
    assert intent["operation"] == "checkout"
    assert (intent["unresolved_fields"], intent["budget"], intent["cuisine"]) == ([], None, None)


@pytest.mark.parametrize(
    "text",
    ["don't checkout", "how do I check out?", "check out the dosa menu", "cancel checkout", "not ready to checkout"],
)
def test_talking_about_checkout_is_not_checking_out(text: str) -> None:
    assert normalize(text, "clarify")["operation"] != "checkout"


# -- 6. replies --------------------------------------------------------------


def test_an_empty_result_says_what_was_looked_for_and_under_which_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    reply, calls = _turn(
        monkeypatch, "north indian lunch below 280 within 35 minutes, vegetarian, no soy", {}, found=False
    )
    for detail in ("North Indian food", "Pune", "vegetarian", "soy", "279", "35 minutes"):
        assert detail in reply
    assert "add_to_cart" not in _names(calls)
    # Limits nobody set are not claimed.
    reply, _ = _turn(monkeypatch, "find rava upma", {"query": "rava upma"}, found=False)
    assert "rava upma" in reply and "limits" not in reply and "allergen" not in reply


def test_an_empty_result_admits_the_cart_narrowed_the_search(monkeypatch: pytest.MonkeyPatch) -> None:
    line = {"dish_id": "D1", "name": "Pav Bhaji", "quantity": 1}
    for text in ("find rava upma", "order a rava upma"):
        reply, _ = _turn(monkeypatch, text, {"query": "rava upma"}, found=False, cart=[line])
        assert "restaurant already in your cart" in reply


@pytest.mark.parametrize(
    "fields",
    [["query"], ["dish_reference", "restaurant_reference"], ["allergens", "diet"], ["max_eta_minutes"], ["x_y"]],
)
def test_questions_use_plain_words(monkeypatch: pytest.MonkeyPatch, fields: list[str]) -> None:
    question = _clarifying_question(fields)
    assert "?" in question and "_" not in question and "query" not in question and "reference" not in question
    reply, calls = _turn(monkeypatch, "something tasty", {"operation": "clarify", "unresolved_fields": fields})
    assert calls == [] and "?" in reply and "query" not in reply and "reference" not in reply


def test_safety_questions_come_first() -> None:
    assert _clarifying_question(["cuisine", "budget", "allergens"]).startswith("Which ingredients must I avoid?")


# -- 7. follow-up phrases ----------------------------------------------------


@pytest.mark.parametrize("proposed", [None, "rava upma"])
@pytest.mark.parametrize(
    "text",
    [
        "I mean rava upma", "I meant the rava upma", "Sorry, I mean rava upma", "no, rava upma", "actually rava upma",
        "I'm talking about rava upma", "rava upma, I mean", "what I meant was rava upma", "well, rava upma then",
        "I'm in the mood for rava upma",
    ],
)
def test_conversational_lead_ins_are_not_part_of_the_dish(text: str, proposed: str | None) -> None:
    assert normalize(text, query=proposed)["query"] == "rava upma"


# -- dish versions -----------------------------------------------------------


@pytest.mark.parametrize("proposed", ["Dabeli (Large)", "Dabeli", "Large", "Dabeli Large", None])
@pytest.mark.parametrize(
    "text",
    [
        "I mean Dabeli (Large)",
        "order dabeli (large) please",
        "add a large dabeli",
        "get me two large dabelis under 500",
        "dabeli, large please",
        "Dabeli (Large) without peanuts",
    ],
)
def test_the_named_version_is_kept_whatever_the_model_returns(text: str, proposed: str | None) -> None:
    reference = normalize(text, "add", query=proposed)["dish_reference"]
    assert str(_catalogue_query(reference)).casefold() == "dabeli (large)"


@pytest.mark.parametrize(
    ("text", "dish"),
    [
        ("add dabeli (no onion)", "dabeli"),
        ("add dabeli (for two)", "dabeli"),
        ("add dabeli (extra spicy)", "dabeli"),
        ("add a dabeli", "dabeli"),
        ("add dabeli (Jumbo)", "dabeli (Jumbo)"),
        ("add a coastal large veg thali", "thali (Coastal) (Large)"),
    ],
)
def test_only_a_version_is_added_to_the_name(text: str, dish: str) -> None:
    query = "thali" if "thali" in text else "dabeli"
    assert normalize(text, "add", query=query)["dish_reference"] == dish


@pytest.mark.parametrize("text", ["large please", "the regular one", "Special!", "a combo"])
def test_a_version_without_a_dish_is_a_question(text: str) -> None:
    result = normalize(text, "add", query=text.split()[0])
    assert (result["operation"], result["dish_reference"]) == ("clarify", None)
    assert result["unresolved_fields"] == ["dish_reference"]


@pytest.mark.parametrize(
    ("text", "name"),
    [("order Dabeli (Large)", "Dabeli (Large)"), ("show me Dabeli (Large)", "Dabeli (Large)")],
)
def test_an_unavailable_version_is_never_replaced_silently(
    monkeypatch: pytest.MonkeyPatch, text: str, name: str
) -> None:
    async def call_tool(self: Any, tool: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((tool, arguments))
        query = str((arguments.get("filters") or {}).get("query")).casefold()
        menu = [{"id": "D1", "name": "Dabeli"}, {"id": "D2", "name": "Dabeli (Combo)"}]
        rows = [{"dish": dish} for dish in menu if query in dish["name"].casefold()]
        payload = {"items": rows if tool == "search_dishes" else [], "cart_version": 7, "version": 7}
        return argparse.Namespace(structuredContent=payload, isError=False)

    monkeypatch.setattr(_Session, "call_tool", call_tool)
    result, calls = _agent_turn(monkeypatch, text, {"operation": "add", "query": "Dabeli"}, {})
    assert f"I couldn't find {name}" in result["result_text"]
    assert "Dabeli, Dabeli (Combo)" in result["result_text"] and "I have not changed your cart" in result["result_text"]
    assert "add_to_cart" not in _names(calls)


# -- questions the profile or the request already answers ---------------------

VEG = {"diet": "veg", "allergens": [], "city": "Bengaluru"}
ANYTHING = {"diet": "nonveg", "allergens": [], "city": "Pune"}


def doubts(text: str, *fields: str, profile: dict[str, Any] = VEG, context: str = "", **provider: Any) -> list[str]:
    value = {"operation": "clarify", "unresolved_fields": list(fields), **provider}
    return _normalize_intent(value, text, profile, context=context).unresolved_fields


@pytest.mark.parametrize(
    ("text", "field"),
    [
        ("get me something hot below 280 that comes in 25 minutes", "city"),
        ("order a dosa in half an hour", "city"),
        ("order a dosa in the next forty minutes", "city"),
        ("order idli, at most 200", "city"),
        ("is there a good dosa", "city"),
        ("get me something hot below 280", "cuisine"),
        ("order anything without soy", "cuisine"),
        ("get me a dosa within 25 minutes", "max_eta_minutes"),
        ("I meant Masala Dosa (Regular)", "diet"),
        ("order a veg thali", "diet"),
        ("order something, I'm vegetarian", "diet"),
    ],
)
def test_known_answers_are_not_asked_for_again(text: str, field: str) -> None:
    assert doubts(text, field) == []


@pytest.mark.parametrize(
    ("text", "field", "profile", "context"),
    [
        ("order a dosa for my sister in Mysore", "city", VEG, ""),
        ("order a dosa, deliver it to my office there", "city", VEG, ""),
        ("find a dosa in my hometown", "city", VEG, ""),
        ("something yummy", "cuisine", VEG, ""),
        ("some other type of cuisine below 300", "cuisine", VEG, ""),
        ("order a curry, no meat please", "diet", ANYTHING, ""),
        ("order a veg thali", "diet", ANYTHING, ""),
        ("vegetarian, or maybe jain", "diet", VEG, ""),
        ("mostly vegetarian", "diet", ANYTHING, ""),
        ("I meant the thali", "diet", ANYTHING, "my guest is vegetarian"),
        ("I meant the thali", "diet", VEG, "my guest is jain"),
        ("I meant the thali", "diet", {"allergens": [], "city": "Pune"}, ""),
        # Doubt about an allergen always reaches the user.
        ("I meant Masala Dosa (Regular)", "allergens", VEG, ""),
        ("order something without that thing I react to, below 280", "allergens", VEG, ""),
    ],
)
def test_real_doubts_are_still_asked(text: str, field: str, profile: dict[str, Any], context: str) -> None:
    assert doubts(text, field, profile=profile, context=context) == [field]


@pytest.mark.parametrize("words", ["comes", "gets here", "reaches me", "is ready", "takes no longer than", "can come"])
def test_delivery_wording_is_not_a_dish(words: str) -> None:
    text = f"I'm vegetarian, get me something spicy below 320 that {words} in 45 minutes, no soy"
    intent = normalize(text, "add")
    assert (intent["operation"], intent["dish_reference"], intent["allergens"]) == ("add", None, ["soy"])
    assert normalize(f"order a masala dosa that {words} in 45 minutes", "add")["dish_reference"] == "masala dosa"


@pytest.mark.parametrize(
    ("text", "operation"),
    [
        ("I'm vegetarian, get me something spicy below 320", "add"),
        ("I am jain. Please order a thali", "add"),
        ("I'm allergic to soy, so get me a curry", "add"),
        ("we\u2019re hungry and order a biryani", "add"),
        ("I'm vegetarian, show me something spicy", "search"),
        ("I'm vegetarian, something spicy below 320", "search"),
        ("I'm vegetarian, can you suggest a curry I could order", "search"),
        ("I'm not sure, get me a curry if it is below 200", "search"),
        ("I'm only looking, my sister said get me a curry", "search"),
    ],
)
def test_a_reason_before_an_order_does_not_hide_it(text: str, operation: str) -> None:
    assert normalize(text, "search")["operation"] == operation


def test_an_allergen_doubt_survives_next_to_answered_ones() -> None:
    assert doubts("order something hot below 280", "allergens", "city", "cuisine", "diet") == ["allergens"]


def test_a_clear_order_is_acted_on_despite_needless_doubts(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = {"operation": "clarify", "unresolved_fields": ["cuisine", "city", "diet", "max_eta_minutes"]}
    reply, calls = _turn(monkeypatch, "order something spicy below 280 that comes in 25 minutes", provider)
    assert "add_to_cart" in _names(calls) and "?" not in reply
    search = next(arguments for name, arguments in calls if name == "search_dishes")["filters"]["constraints"]
    assert (search["max_total"], search["max_eta_minutes"], search["min_spice"]) == (279, 25, 4)
