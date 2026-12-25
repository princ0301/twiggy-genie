"""P6-C4F: a request survives the question the agent asks about it.

The model is replaced by one that forgets everything said earlier and guesses badly,
so every remembered quantity, dish and limit has to come from the agent itself.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
from typing import Any

import pytest

from backend.config import Settings
from backend.genie_agent import (
    _ABANDON_ONLY,
    _PENDING_MAX_AGE_SECONDS,
    GenieAgent,
    _is_read_only_request,
    _only_lists_allergens,
    _parse_budget,
    _parse_quantity,
    _parse_spice,
    _stated_quantity,
    _text_eta,
)
from tests.test_p6_c4a3 import _Session, _Stream

MENU = {
    f"D{number}": {"id": f"D{number}", "name": name, "restaurant_id": "R1", "spice_level": 2, "allergens": allergens}
    for number, (name, allergens) in enumerate(
        [
            ("Dabeli", []), ("Dabeli (Large)", []), ("Medu Vada (Large)", []), ("Medu Vada (Special)", []),
            ("Jeera Rice", []), ("Masala Dosa (Regular)", ["dairy"]), ("Masala Dosa (Large)", ["dairy"]),
        ]
    )
}  # fmt: skip


class _Shop(_Session):
    """A cart and catalogue behind the MCP contract the agent uses."""

    cart: dict[str, int] = {}
    calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        cls = type(self)
        cls.calls.append((name, copy.deepcopy(arguments)))
        payload: dict[str, Any] = {}
        if name == "search_dishes":
            filters = arguments["filters"]
            query = str(filters.get("query") or "").casefold()
            avoid = set(filters["constraints"].get("exclude_allergens") or [])
            rows = [dish for dish in MENU.values() if query in dish["name"].casefold()]
            rows = [dish for dish in rows if not avoid & {*dish["allergens"]}]
            rows.sort(key=lambda dish: dish["name"].casefold() != query)
            payload = {"items": [{"dish": dish} for dish in rows], "cart_version": 1}
        elif name == "add_to_cart":
            dish, operation = arguments["dish_id"], arguments["operation"]
            if operation == "remove":
                cls.cart.pop(dish, None)
            else:
                cls.cart[dish] = arguments["quantity"] + (cls.cart.get(dish, 0) if operation == "add" else 0)
        if name in {"add_to_cart", "view_cart"}:
            lines = [
                {"dish_id": key, "name": MENU[key]["name"], "quantity": count, "spice_level": 2}
                for key, count in cls.cart.items()
            ]
            payload = {"items": lines, "version": 1}
        return argparse.Namespace(structuredContent=payload, isError=False)


class Chat:
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, cart: dict[str, int] | None = None, allergens: list[str] | None = None
    ) -> None:
        self.allergens = allergens or []
        _Shop.cart, _Shop.calls = dict(cart or {}), []
        monkeypatch.setattr("backend.genie_agent.streamable_http_client", lambda *_a, **_k: _Stream())
        monkeypatch.setattr("backend.genie_agent.ClientSession", _Shop)
        self.checkpoint: dict[str, Any] = {}
        self.model_calls = 0
        self.said: list[str] = []

    def say(self, text: str, operation: str = "clarify", **intent: Any) -> str:
        agent = GenieAgent(
            Settings(app_env="test", genie_provider="deterministic"),
            token="t",
            profile={"user_id": "u", "diet": "nonveg", "allergens": self.allergens, "city": "Pune"},
            checkpoint=self.checkpoint,
            emit=lambda *_: None,
        )

        history = [{"role": "user", "content": words} for words in self.said]
        self.said.append(text)

        async def extract(_text: str, _state: Any) -> dict[str, Any]:
            self.model_calls += 1
            return {"operation": operation, **intent}

        agent.provider.extract = extract  # type: ignore[method-assign]
        result = asyncio.run(agent.run(thread_id="t", turn_sequence=1, text=text, request_id="r", history=history))
        self.checkpoint = result["checkpoint"]
        return str(result["result_text"])

    @property
    def cart(self) -> dict[str, int]:
        return {MENU[dish]["name"]: count for dish, count in _Shop.cart.items()}


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> Chat:
    return Chat(monkeypatch)


@pytest.mark.parametrize(
    "first,answer,expected",
    [
        ("make it two", "I mean Dabeli (Large)", {"Dabeli (Large)": 2}),
        ("make that three", "the jeera rice", {"Jeera Rice": 3}),
        ("set it to four please", "Medu Vada (Special), thanks", {"Medu Vada (Special)": 4}),
        # Saying it as an order, or using the words that asked, changes nothing.
        ("make it two", "add Dabeli (Large)", {"Dabeli (Large)": 2}),
        ("make it two", "make it Dabeli (Large)", {"Dabeli (Large)": 2}),
        ("order two please", "jeera rice", {"Jeera Rice": 2}),
    ],
)
@pytest.mark.parametrize("operation", ["add", "search", "clarify", "set_quantity"])
def test_quantity_given_before_the_dish_is_kept(
    chat: Chat, first: str, answer: str, expected: dict[str, int], operation: str
) -> None:
    assert "?" in chat.say(first, "set_quantity" if "make" in first or "set" in first else "add")
    assert chat.cart == {}
    chat.say(answer, operation)
    assert chat.cart == expected
    assert "pending_request" not in chat.checkpoint


def test_repeating_the_quantity_does_not_add_more(chat: Chat) -> None:
    chat.say("make it two", "set_quantity")
    chat.say("I mean Dabeli (Large)", "add", quantity=1)
    chat.say("make it two", "set_quantity")
    assert chat.cart == {"Dabeli (Large)": 2}


def test_dish_given_before_the_quantity_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    chat = Chat(monkeypatch, {"D0": 1, "D4": 1})
    assert "How many Dabeli" in chat.say("change the dabeli quantity", "set_quantity", query="dabeli")
    chat.say("three")
    assert chat.cart == {"Dabeli": 3, "Jeera Rice": 1}
    assert "How many portions" in chat.say("order some Medu Vada (Large)", "add", unresolved_fields=["quantity"])
    chat.say("2 please")
    assert chat.cart["Medu Vada (Large)"] == 2


def test_several_questions_keep_everything_already_said(chat: Chat) -> None:
    chat.say("make it two", "set_quantity")
    assert "2 of" in chat.say("no soy please", "clarify")
    assert "Here are eligible dishes" in chat.say("show me what medu vada you have", "search", query="medu vada")
    assert chat.cart == {}
    reply = chat.say("Medu Vada (Jumbo)", "add")
    assert "Which one would you like?" in reply and chat.cart == {}
    chat.say("the large one", "add", quantity=1)
    assert chat.cart == {"Medu Vada (Large)": 2}
    added = next(arguments for name, arguments in _Shop.calls if name == "add_to_cart")
    assert added["constraints"]["exclude_allergens"] == ["soy"]


def test_unavailable_version_keeps_the_quantity_and_never_swaps(chat: Chat) -> None:
    chat.say("order three Medu Vada (Jumbo)", "add")
    assert chat.cart == {}
    chat.say("Medu Vada (Special)", "search")
    assert chat.cart == {"Medu Vada (Special)": 3}


@pytest.mark.parametrize(
    "change,expected",
    [
        ("actually three", 3), ("no, make it 4", 4), ("just one", 1),
    ],
)  # fmt: skip
def test_quantity_changed_while_the_question_is_open(chat: Chat, change: str, expected: int) -> None:
    chat.say("make it two", "set_quantity")
    assert "?" in chat.say(change, "set_quantity")
    assert chat.cart == {}
    chat.say("Dabeli (Large)", "clarify")
    assert chat.cart == {"Dabeli (Large)": expected}


@pytest.mark.parametrize(
    "answer,expected",
    [
        ("three Dabeli (Large)", 3), ("I meant one Dabeli (Large)", 1), ("Dabeli (Large) x4", 4),
        ("Dabeli (Large), 5 of them", 5), ("Dabeli (Large), in 40 minutes under 300", 2),
    ],
)  # fmt: skip
def test_a_quantity_in_the_answer_wins(chat: Chat, answer: str, expected: int) -> None:
    chat.say("make it two", "set_quantity")
    chat.say(answer, "add")
    assert chat.cart == {"Dabeli (Large)": expected}


def test_existing_lines_are_set_added_to_or_reduced_as_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    for first, operation, expected in (
        ("change the masala dosa to four", "set_quantity", 4),
        ("two more masala dosa", "add", 3),
        ("remove one masala dosa", "remove", None),
    ):
        chat = Chat(monkeypatch, {"D5": 1, "D6": 1})
        assert "Which cart item" in chat.say(first, operation, query="masala dosa"), first
        assert chat.cart == {"Masala Dosa (Regular)": 1, "Masala Dosa (Large)": 1}
        chat.say("the large one", "add")
        after = {"Masala Dosa (Regular)": 1} | ({"Masala Dosa (Large)": expected} if expected else {})
        assert chat.cart == after, first


def test_a_dish_that_is_not_in_the_cart_is_not_added_by_a_cart_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    chat = Chat(monkeypatch, {"D4": 1})
    chat.say("change the dabeli to three", "set_quantity", query="dabeli")
    chat.say("Medu Vada (Large)", "add")
    assert chat.cart == {"Jeera Rice": 1}
    chat.say("jeera rice", "add")
    assert chat.cart == {"Jeera Rice": 3}


@pytest.mark.parametrize(
    "words", ["never mind", "Forget it.", "cancel that please", "no thanks", "no", "I've changed my mind", "stop"]
)
def test_cancelling_forgets_the_request_without_the_model(chat: Chat, words: str) -> None:
    chat.say("make it two", "set_quantity")
    asked = chat.model_calls
    assert "dropped that request" in chat.say(words, "cancel")
    assert chat.model_calls == asked
    chat.say("Dabeli (Large)", "search")
    assert chat.cart == {}


def test_cancelling_and_ordering_something_else_starts_afresh(chat: Chat) -> None:
    chat.say("make it two", "set_quantity")
    chat.say("never mind, order a jeera rice", "add")
    assert chat.cart == {"Jeera Rice": 1}
    assert not _ABANDON_ONLY.fullmatch("cancel my order")
    assert not _ABANDON_ONLY.fullmatch("no, the large one")


def test_moving_on_drops_the_request(chat: Chat) -> None:
    chat.say("make it two", "set_quantity")
    chat.say("where is my order", "track")
    chat.say("Dabeli (Large)", "search")
    assert chat.cart == {}


def test_questions_and_browsing_never_complete_an_order(chat: Chat) -> None:
    chat.say("make it two", "set_quantity")
    for words in ("is the Dabeli (Large) spicy?", "show me Dabeli (Large)", "what is in the Dabeli (Large)"):
        chat.say(words, "add", query="Dabeli (Large)")
        assert chat.cart == {}, words
    chat.say("Dabeli (Large)", "search")
    assert chat.cart == {"Dabeli (Large)": 2}


def test_browsing_that_needed_a_question_stays_browsing(chat: Chat) -> None:
    assert "?" in chat.say("something yummy", "search")
    assert "Here are eligible dishes" in chat.say("I meant jeera rice", "search")
    assert chat.cart == {}


def test_a_request_expires(chat: Chat) -> None:
    chat.say("make it two", "set_quantity")
    chat.checkpoint["pending_request"]["asked_at"] -= _PENDING_MAX_AGE_SECONDS + 1
    chat.say("Dabeli (Large)", "search")
    assert chat.cart == {}


def test_an_allergen_doubt_blocks_the_order_until_it_is_answered(chat: Chat) -> None:
    doubt = {"unresolved_fields": ["allergens"]}
    assert "Which ingredients must I avoid?" in chat.say("order two masala dosa, I have an allergy", "add", **doubt)
    # Naming a dish does not answer the question about allergens.
    assert "Which ingredients must I avoid?" in chat.say("Dabeli (Large)", "add")
    assert chat.cart == {}
    chat.say("soy and peanuts", "clarify", **doubt)
    assert chat.cart == {"Dabeli (Large)": 2}
    added = next(arguments for name, arguments in _Shop.calls if name == "add_to_cart")
    assert added["constraints"]["exclude_allergens"] == ["peanut", "soy"]


def test_no_allergies_is_an_answer(chat: Chat) -> None:
    chat.say("order two Dabeli (Large), I have an allergy", "add", unresolved_fields=["allergens"])
    chat.say("none", "clarify", unresolved_fields=["allergens"])
    assert chat.cart == {"Dabeli (Large)": 2}


def test_limits_hold_across_turns_and_only_safety_accumulates(chat: Chat) -> None:
    chat.say("order two vegetarian dishes below 400 without dairy", "add", unresolved_fields=["allergens"])
    chat.say("no peanuts, and below 500", "clarify")
    chat.say("jeera rice", "add", diet="nonveg")
    [limits] = [arguments["constraints"] for name, arguments in _Shop.calls if name == "add_to_cart"][-1:]
    assert limits["diet"] == "veg" and limits["exclude_allergens"] == ["dairy", "peanut"]
    assert limits["max_total"] == 499


@pytest.mark.parametrize(
    "text,proposed,expected",
    [
        ("the large one", 1, None), ("this one", 1, None), ("one", None, 1), ("two", None, 2),
        ("I mean two dabeli", None, 2),
        ("dabeli under 200", 200, None), ("within 30 minutes", 30, None), ("dabeli, two plates", None, 2),
        ("not two but three", 3, None), ("a couple", None, 2), ("dabeli", 2, None),
    ],
)  # fmt: skip
def test_stated_quantity(text: str, proposed: int | None, expected: int | None) -> None:
    assert _stated_quantity(text, proposed) == expected


@pytest.mark.parametrize("words", ["order two please, no peanuts", "get me three, under 500 in total", "order 4"])
def test_a_count_without_a_dish_is_asked_about(chat: Chat, words: str) -> None:
    assert "Which dish would you like" in chat.say(words, "add")
    assert chat.cart == {}


def test_changing_the_quantity_without_a_number_asks_for_it(monkeypatch: pytest.MonkeyPatch) -> None:
    chat = Chat(monkeypatch, {"D4": 1})
    assert "How many Jeera Rice" in chat.say("change the quantity of my jeera rice", "add", query="jeera rice")
    assert chat.cart == {"Jeera Rice": 1}
    chat.say("six")
    assert chat.cart == {"Jeera Rice": 6}


@pytest.mark.parametrize(
    "words", ["oh sorry, the Dabeli (Large)", "alright, Dabeli (Large) then", "hmm, Dabeli (Large)"]
)
def test_filler_words_are_not_a_dish(chat: Chat, words: str) -> None:
    chat.say("make it two", "set_quantity")
    chat.say(words, "add")
    assert chat.cart == {"Dabeli (Large)": 2}


def test_a_size_the_catalogue_lacks_is_never_dropped(chat: Chat) -> None:
    reply = chat.say("order two Medu Vada (Family)", "add", query="Medu Vada")
    assert "couldn't find Medu Vada (Family)" in reply and chat.cart == {}
    chat.say("the large one then", "add")
    assert chat.cart == {"Medu Vada (Large)": 2}


@pytest.mark.parametrize("words", ["what is a dabeli like?", "is the dabeli spicy", "does the dabeli have nuts?"])
def test_a_question_about_a_dish_adds_nothing(chat: Chat, words: str) -> None:
    chat.say(words, "add", query="dabeli")
    assert chat.cart == {}
    assert not _is_read_only_request("what about the large one")


@pytest.mark.parametrize("start", ["nothing", "none", "no dish", "not", "nothing that's", "without going"])
def test_a_negated_limit_is_never_reversed(start: str) -> None:
    spice = _parse_spice(f"{start} above spice level 2")
    assert (spice.minimum, spice.maximum) == (None, 2)
    if start in {"nothing", "none", "not", "without going"}:
        assert _parse_budget(f"{start} over 300 rupees") == (300, True)


def test_other_ways_to_state_a_limit() -> None:
    assert _parse_spice("nothing below spice level 3").minimum == 3
    assert _parse_budget("nothing below 300") is None
    for words in ("not more than 30 minutes", "nothing that takes longer than 30 minutes", "at most 30 minutes"):
        assert _text_eta(words) == 30
        assert _parse_budget(words) is None


@pytest.mark.parametrize(
    "words,expected",
    [
        ("make that twelve", 12), ("make it twenty-five", 25), ("set it to twenty five please", 25),
        ("make it sixteen", 16), ("order thirty dabeli", 30), ("dabeli in twenty five minutes", None),
    ],
)  # fmt: skip
def test_counts_above_ten_in_words(words: str, expected: int | None) -> None:
    assert _parse_quantity(words)[1] == expected


def test_a_count_from_a_finished_request_is_not_reused(chat: Chat) -> None:
    chat.say("order three jeera rice", "add", query="jeera rice")
    assert "How many Jeera Rice" in chat.say("change the quantity of my jeera rice", "set_quantity", quantity=3)
    chat.say("never mind")
    chat.say("order a Dabeli (Large)", "add", query="Dabeli (Large)", quantity=3)
    assert chat.cart == {"Jeera Rice": 3, "Dabeli (Large)": 1}


def test_a_plain_list_of_allergens_is_not_asked_about_again(chat: Chat) -> None:
    chat.say("make it three", "set_quantity")
    assert "Which dish" in chat.say("no peanuts please", "clarify", unresolved_fields=["allergens"])
    chat.say("Dabeli (Large)", "add")
    assert chat.cart == {"Dabeli (Large)": 3}


@pytest.mark.parametrize(
    "words,plain",
    [
        ("no peanuts please", True), ("no soy or dairy", True), ("without tree nuts", True),
        ("no nuts", False), ("no peanuts or mushrooms", False), ("maybe no peanuts", False),
        ("I have some allergies", False), ("nothing I am allergic to", False), ("jeera rice", False),
    ],
)  # fmt: skip
def test_unclear_allergies_are_still_a_doubt(chat: Chat, words: str, plain: bool) -> None:
    assert _only_lists_allergens(words) is plain
    chat.say("make it three", "set_quantity")
    reply = chat.say(words, "clarify", unresolved_fields=["allergens"])
    assert ("Which ingredients must I avoid?" in reply) is not plain


@pytest.mark.parametrize(
    "first", ["could you do three of those", "I'll have three of them", "let's do three", "three of those please"]
)
@pytest.mark.parametrize("operation", ["clarify", "add", "search"])
def test_three_of_those_is_a_count(chat: Chat, first: str, operation: str) -> None:
    assert "?" in chat.say(first, operation)
    chat.say("Dabeli (Large)", "search")
    assert chat.cart == {"Dabeli (Large)": 3}


def test_a_refused_dish_does_not_lose_the_quantity(monkeypatch: pytest.MonkeyPatch) -> None:
    chat = Chat(monkeypatch, allergens=["soy"])
    chat.say("make it three", "set_quantity")
    assert "I cannot add that" in chat.say("soy noodles", "add", query="soy noodles")
    assert chat.cart == {}
    chat.say("Dabeli (Large) then", "add")
    assert chat.cart == {"Dabeli (Large)": 3}


@pytest.mark.parametrize("field", ["dish_reference", "query", "diet"])
def test_whichever_question_was_asked_an_empty_cart_takes_the_new_dish(chat: Chat, field: str) -> None:
    chat.say("make it two, I don't want to spend more than 600", "set_quantity", unresolved_fields=[field])
    chat.say("vegetarian, Dabeli (Large)" if field == "diet" else "Dabeli (Large)", "add")
    assert chat.cart == {"Dabeli (Large)": 2}
    assert _Shop.calls[-1][1]["constraints"]["max_total"] == 600


def test_a_cart_with_other_dishes_is_still_not_guessed_at(monkeypatch: pytest.MonkeyPatch) -> None:
    chat = Chat(monkeypatch, {"D4": 1})
    question = chat.say("make it two, maybe vegetarian", "set_quantity", unresolved_fields=["diet"])
    assert "particular diet" in question
    assert "couldn't find Dabeli (Large) in your cart" in chat.say("vegetarian, Dabeli (Large)", "add")
    assert chat.cart == {"Jeera Rice": 1}
