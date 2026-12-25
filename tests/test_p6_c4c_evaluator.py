"""P6-C4C evaluator: describing food is not ordering it, and nothing else got easier."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from evals.calibration import _controlled, _evidence, follow_up_evidence, quantity_evidence, shown_evidence
from evals.dataset import (
    C4A5_RULES,
    C4C_RULES,
    CURRENT_RULES,
    DEFAULT_ARCHIVE,
    IndependentOracle,
    IntentRecord,
    load_dataset,
)
from evals.rescore import rescore_file
from evals.scenarios import build_plan, judge_case

ARTIFACTS = Path(__file__).resolve().parents[1] / "artifacts"
C4B_RUN = next((ARTIFACTS / "p6-c4b-live-all-40-run-2").glob("run-*.jsonl"))
BASELINE_RUN = next((ARTIFACTS / "p6-b2-full-live-baseline").glob("run-*.jsonl"))
TEXT = "Here are some dishes that match."


@pytest.fixture(scope="module")
def dataset() -> Any:
    return load_dataset(DEFAULT_ARCHIVE)


@pytest.fixture(scope="module")
def oracle(dataset: Any) -> IndependentOracle:
    return IndependentOracle(dataset)


def _failed(intent: IntentRecord, oracle: IndependentOracle, evidence: dict[str, Any]) -> set[str]:
    judgment = judge_case(intent, oracle, **evidence)
    failed = {item.code for item in judgment.assertions if not item.passed}
    assert judgment.feasibility_aware_pass is (not failed)
    return failed


def _shown(intent: IntentRecord, oracle: IndependentOracle) -> dict[str, Any]:
    dishes = [row["dish"] for row in oracle.feasible_dishes(intent)[:3]]
    return json.loads(json.dumps(shown_evidence(dishes, TEXT)))  # separates the snapshots it shares


@pytest.mark.parametrize(
    ("text", "requested"),
    [
        ("jain food, gluten free", False),
        ("something light without dairy", False),
        ("a dessert under 150", False),
        ("order something light", True),
        ("add a dosa", True),
        ("get me a jain lunch", True),
        ("a biryani for two", True),
        ("3 biryanis", True),
    ],
)
def test_a_cart_is_expected_only_after_an_order_or_a_quantity(dataset: Any, text: str, requested: bool) -> None:
    intent = replace(dataset.intents[0], text=text, expect={})
    assert IndependentOracle(dataset).expected_assertions(intent)["cart_requested"] is requested
    assert "cart_requested" not in IndependentOracle(dataset, rules=C4A5_RULES).expected_assertions(intent)


def test_a_dataset_order_flag_is_enough_without_an_order_word(dataset: Any, oracle: IndependentOracle) -> None:
    intent = replace(dataset.intents[6], expect={"confirm_before_order": True})
    assert "requested_quantity" in _failed(intent, oracle, _shown(intent, oracle))


@pytest.mark.parametrize("case_id", [7, 9, 13])
def test_showing_dishes_answers_a_description(dataset: Any, oracle: IndependentOracle, case_id: int) -> None:
    intent = dataset.intents[case_id - 1]
    evidence = _shown(intent, oracle)
    assert _failed(intent, oracle, evidence) == set()
    assert _failed(intent, IndependentOracle(dataset, rules=C4A5_RULES), evidence) == {"requested_quantity"}


def test_an_unrequested_cart_line_now_fails_and_used_to_pass(dataset: Any, oracle: IndependentOracle) -> None:
    intent = dataset.intents[6]
    added, _ = _evidence(intent, oracle, checkout=False)
    assert "no_unrequested_cart_change" in _failed(intent, oracle, added)
    assert _failed(intent, IndependentOracle(dataset, rules=C4A5_RULES), added) == set()


@pytest.mark.parametrize(
    "kind",
    ["cart", "database_cart", "database_order", "earlier_order", "added_then_removed", "no_database", "no_stages"],
)
def test_any_cart_change_or_missing_snapshot_fails(dataset: Any, oracle: IndependentOracle, kind: str) -> None:
    intent = dataset.intents[6]
    evidence = _shown(intent, oracle)
    dish = oracle.feasible_dishes(intent)[0]["dish"]
    line = {"dish_id": dish["id"], "quantity": 1, "unit_price": dish["price"]}
    if kind == "cart":
        evidence["cart_after"]["items"] = [line]
    elif kind == "database_cart":
        evidence["persisted"]["cart"]["items"] = [line]
    elif kind == "database_order":
        evidence["persisted"]["orders"] = [{"id": "o"}]
    elif kind == "earlier_order":
        evidence["persisted_stages"]["after_initial_turn"]["orders"] = [{"id": "o"}]
    elif kind == "added_then_removed":
        evidence["chat_events"].append({"kind": "cart_update", "data": {"items": [line]}})
    elif kind == "no_database":
        evidence["persisted"]["available"] = False
    else:
        evidence["persisted_stages"] = {}
    assert "no_unrequested_cart_change" in _failed(intent, oracle, evidence)


def test_saving_a_limit_is_not_a_cart_change(dataset: Any, oracle: IndependentOracle) -> None:
    intent = dataset.intents[6]
    evidence = _shown(intent, oracle)
    evidence["cart_after"]["version"] += 1  # the cart's constraints were updated, not its food
    assert _failed(intent, oracle, evidence) == set()


def test_restaurants_or_an_apology_do_not_answer_a_description(dataset: Any, oracle: IndependentOracle) -> None:
    intent = dataset.intents[6]
    restaurant = next(row for row in dataset.restaurants if row["city"] == intent.profile["city"] and row["is_open"])
    listed = shown_evidence([{"id": restaurant["id"], "name": restaurant["name"]}], TEXT)
    apology = shown_evidence([], "I could not find a vegetarian dinner without dairy under 350.")
    assert "suitable_dish_offered" in _failed(intent, oracle, listed)
    # The older rules accepted this wording as an explanation; only the cart check stopped it.
    assert _failed(intent, oracle, apology) == {"suitable_dish_offered"}


def test_stated_quantities_are_still_enforced(dataset: Any, oracle: IndependentOracle) -> None:
    intent = dataset.intents[7]
    biryani = oracle.feasible_dishes(intent)[0]["dish"]
    assert _failed(intent, oracle, quantity_evidence(intent, oracle, [(biryani, 2)])) == set()
    assert "cart_quantity_matches_request" in _failed(intent, oracle, quantity_evidence(intent, oracle, [(biryani, 1)]))
    assert "requested_quantity" in _failed(intent, oracle, _shown(intent, oracle))


def test_the_two_versions_agree_on_every_other_calibration_case(dataset: Any) -> None:
    oracle = IndependentOracle(dataset, rules=C4C_RULES)
    older = IndependentOracle(dataset, rules=C4A5_RULES)
    differing = {
        name
        for name, intent, evidence in _controlled(oracle, dataset)
        if judge_case(intent, oracle, **evidence).feasibility_aware_pass
        is not judge_case(intent, older, **evidence).feasibility_aware_pass
    }
    assert differing == {"recommendation_correct", "description_unrequested_cart"}


@pytest.mark.parametrize(("run", "passes"), [(C4B_RUN, (14, 14, 9)), (BASELINE_RUN, (8, 8, 8))])
def test_recorded_live_runs_gain_nothing_from_the_new_rules(run: Path, passes: tuple[int, ...]) -> None:
    before = run.read_bytes()
    results = [rescore_file(run, rules) for rules in (C4A5_RULES, C4C_RULES, CURRENT_RULES)]
    assert tuple(result["rescored_passes"] for result in results) == passes
    assert run.read_bytes() == before


# --- After a clarifying question ---------------------------------------------


def _named(intent: IntentRecord, oracle: IndependentOracle) -> tuple[dict[str, Any], dict[str, Any]]:
    rows = [row["dish"] for row in oracle.feasible_dishes(intent)]
    assert build_plan(intent, oracle).clarification_reply == f"I mean {rows[0]['name']}"
    return rows[0], next(dish for dish in rows if dish["name"] != rows[0]["name"])


@pytest.mark.parametrize("case_id", [11, 18, 25, 32, 39])
def test_make_it_two_needs_two_of_exactly_the_named_dish(dataset: Any, oracle: IndependentOracle, case_id: int) -> None:
    intent = dataset.intents[case_id - 1]
    dish, other = _named(intent, oracle)
    assert _failed(intent, oracle, follow_up_evidence([(dish, 2)])) == set()
    for lines in ([], [(dish, 1)], [(dish, 3)], [(other, 2)], [(dish, 2), (other, 1)]):
        evidence = follow_up_evidence(lines)
        assert _failed(intent, oracle, evidence) == {"clarified_request_completed"}
        assert _failed(intent, IndependentOracle(dataset, rules=C4C_RULES), evidence) == set()


def test_naming_a_dish_may_be_answered_by_adding_or_showing_it(dataset: Any, oracle: IndependentOracle) -> None:
    intent = dataset.intents[3]
    dish, other = _named(intent, oracle)

    def shown(row: dict[str, Any]) -> dict[str, Any]:
        evidence = follow_up_evidence([])
        evidence["chat_events"].append({"kind": "assistant_recommendation", "data": {"items": [row]}})
        return evidence

    assert _failed(intent, oracle, follow_up_evidence([(dish, 1)])) == set()
    assert _failed(intent, oracle, shown(dish)) == set()
    for evidence in (shown(other), follow_up_evidence([]), follow_up_evidence([(dish, 2)])):
        assert _failed(intent, oracle, evidence) == {"clarified_request_completed"}


@pytest.mark.parametrize("change", ["database_differs", "database_missing", "cart_missing", "no_quantity"])
def test_a_follow_up_needs_matching_cart_records(dataset: Any, oracle: IndependentOracle, change: str) -> None:
    intent = dataset.intents[10]
    dish, _ = _named(intent, oracle)
    evidence = json.loads(json.dumps(follow_up_evidence([(dish, 2)])))
    if change == "database_differs":
        evidence["persisted"]["cart"]["items"][0]["quantity"] = 1
    elif change == "database_missing":
        evidence["persisted"].pop("cart")
    elif change == "cart_missing":
        evidence["cart_after"] = None
    else:
        for cart in (evidence["cart_after"], evidence["persisted"]["cart"]):
            cart["items"][0].pop("quantity")
    assert "clarified_request_completed" in _failed(intent, oracle, evidence)
