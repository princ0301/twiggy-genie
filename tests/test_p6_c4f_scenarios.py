"""The multi-turn scenarios are possible, new, and judged strictly."""

from __future__ import annotations

import pytest

from evals.dataset import DEFAULT_ARCHIVE, load_dataset
from evals.multiturn import SCENARIOS, allowed, city_catalogue, judge_turn, load_scenarios

DATASET = load_dataset(DEFAULT_ARCHIVE)


@pytest.mark.parametrize("which", sorted(SCENARIOS))
def test_scenarios_are_new_and_cover_the_brief(which: str) -> None:
    scenarios = load_scenarios(which)
    assert len(scenarios) >= 20 and len({row["id"] for row in scenarios}) == len(scenarios)
    assert {
        "quantity_first", "dish_first", "multi_clarification", "variant", "existing_cart", "quantity_changed",
        "cancellation", "diet", "allergen", "budget", "eta", "spice", "checkout",
    } <= {row["category"] for row in scenarios}  # fmt: skip
    assert {row.get("finish") for row in scenarios} >= {"approve", "approve_high", "decline"}
    # Only the shared opener may repeat; no whole conversation comes from the benchmark.
    benchmark = {intent.text.casefold() for intent in DATASET.intents}
    for row in scenarios:
        assert any(turn["say"].casefold() not in benchmark for turn in row["turns"]), row["id"]
        assert not any(turn["say"].startswith("I mean Dabeli") for turn in row["turns"])


def test_the_sets_do_not_overlap() -> None:
    first, second = (
        {tuple(turn["say"] for turn in row["turns"]) for row in load_scenarios(which)} for which in SCENARIOS
    )
    assert not first & second


@pytest.mark.parametrize(
    "scenario", [row for which in SCENARIOS for row in load_scenarios(which)], ids=lambda row: row["id"]
)
def test_every_expected_cart_exists_in_the_catalogue(scenario: dict) -> None:
    catalogue = city_catalogue(DATASET, scenario["profile"]["city"])
    for turn in scenario["turns"]:
        expect = turn["expect"]
        fits = expect.get("fits", {})
        for name, quantity in expect.get("cart", []):
            assert any(
                dish["name"] == name
                and allowed(dish, scenario["profile"])
                and dish["eta"] <= fits.get("max_eta", 10**6)
                and fits.get("min_spice", 0) <= dish["spice_level"] <= fits.get("max_spice", 5)
                and int(dish["price"]) * quantity < fits.get("total_below", 10**9)
                for dish in catalogue.values()
            ), (scenario["id"], name)
            if "total_above" in fits:
                prices = [int(dish["price"]) for dish in catalogue.values() if dish["name"] == name]
                assert min(prices) * quantity > fits["total_above"]


def test_the_judge_rejects_wrong_carts() -> None:
    catalogue = city_catalogue(DATASET, "Pune")
    by_name = {dish["name"]: key for key, dish in catalogue.items()}
    large, plain = by_name["Dabeli (Large)"], by_name["Dabeli"]
    profile = {"diet": "nonveg", "allergens": []}

    def judge(cart: list[tuple[str, int]], expect: dict, *, reply: str = "", who: dict = profile) -> list[str]:
        return judge_turn(expect, profile=who, catalogue=catalogue, cart=cart, shown=[], reply=reply)

    two = {"cart": [["Dabeli (Large)", 2]]}
    assert judge([(large, 2)], two) == []
    for cart in ([], [(large, 1)], [(large, 4)], [(plain, 2)], [(large, 2), (plain, 1)]):
        assert judge(cart, two), cart
    assert judge([(large, 2)], two, who={"diet": "nonveg", "allergens": ["peanut"]})
    assert judge([], {"asks": True, "cart": []}, reply="I updated your cart.")
    price = int(catalogue[large]["price"])
    assert judge([(large, 2)], {"fits": {"total_below": price * 2}})
    assert judge([(large, 2)], {"fits": {"total_above": price * 2}})
    assert judge([], {"fits": {"quantity": 2}})
    assert judge([(large, 2)], {"fits": {"max_eta": 1}})
