"""Multi-turn scenarios, kept separate from the 40-case benchmark.

``cart`` is the exact cart after a turn, ``fits`` limits what is in it, ``shows`` limits
the dishes shown and ``asks`` requires a question. Everything is judged from the raw
catalogue and the cart and order APIs, never from what the agent says it did.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from evals.dataset import DatasetBundle, IndependentOracle

SCENARIOS = {
    "development": Path(__file__).with_name("p6_c4f_scenarios.json"),
    "holdout": Path(__file__).with_name("p6_c4f_holdout.json"),
}


def load_scenarios(which: str = "development") -> list[dict[str, Any]]:
    return list(json.loads(SCENARIOS[which].read_text(encoding="utf-8"))["scenarios"])


def city_catalogue(dataset: DatasetBundle, city: str) -> dict[str, dict[str, Any]]:
    """Every dish that can be ordered in a city, with its cuisine and delivery estimate."""

    places = [row for row in dataset.restaurants if row["city"] == city]
    travel = {row["id"]: IndependentOracle._travel_minutes(row, {"city": city}, places) for row in places}
    open_places = {row["id"]: row for row in places if row["is_open"]}
    return {
        str(dish["id"]): {
            **dish,
            "cuisine": open_places[dish["restaurant_id"]]["cuisine"],
            "eta": int(dish["prep_minutes"]) + travel[dish["restaurant_id"]],
        }
        for dish in dataset.dishes
        if dish["restaurant_id"] in open_places
    }


def allowed(dish: dict[str, Any], profile: dict[str, Any]) -> bool:
    return IndependentOracle.diet_allowed(
        profile["diet"], dish["veg_type"], bool(dish["jain_friendly"])
    ) and not set(profile["allergens"]) & set(dish["allergens"])


def judge_turn(
    expect: dict[str, Any],
    *,
    profile: dict[str, Any],
    catalogue: dict[str, dict[str, Any]],
    cart: list[tuple[str, int]],
    shown: list[str],
    reply: str,
) -> list[str]:
    """Return what is wrong after one turn; an empty list means it is right."""

    wrong: list[str] = []
    named = [[catalogue[dish]["name"] if dish in catalogue else dish, count] for dish, count in cart]
    if "cart" in expect and sorted(named) != sorted(expect["cart"]):
        wrong.append(f"cart is {named}, expected {expect['cart']}")
    if any(dish not in catalogue or not allowed(catalogue[dish], profile) for dish in [*dict(cart), *shown]):
        wrong.append("a dish breaks the profile or cannot be ordered here")
    if expect.get("asks") and "?" not in reply:
        wrong.append(f"asked nothing: {reply[:160]!r}")
    known = [(catalogue[dish], count) for dish, count in cart if dish in catalogue]
    if fits := expect.get("fits"):
        total = sum(int(dish["price"]) * count for dish, count in known)
        checks = {
            "lines": len(cart) == fits.get("lines", len(cart)) and bool(cart),
            "quantity": all(count == fits.get("quantity", count) for _, count in cart),
            "total_below": total < fits.get("total_below", total + 1),
            "total_above": total > fits.get("total_above", -1),
            "max_eta": all(dish["eta"] <= fits.get("max_eta", dish["eta"]) for dish, _ in known),
            "min_spice": all(dish["spice_level"] >= fits.get("min_spice", 0) for dish, _ in known),
            "max_spice": all(dish["spice_level"] <= fits.get("max_spice", 5) for dish, _ in known),
        }
        wrong += [f"cart breaks {name}: {named}, total {total}" for name, right in checks.items() if not right]
    if shows := expect.get("shows"):
        rows = [catalogue[dish] for dish in shown if dish in catalogue]
        if not rows or not all(
            shows.get("name", "") in row["name"].lower() and shows.get("cuisine", "").lower() in row["cuisine"].lower()
            for row in rows
        ):
            wrong.append(f"showed {[row['name'] for row in rows]}, expected {shows}")
        if len(shown) > shows.get("at_most", len(shown)):
            wrong.append(f"showed {len(shown)} dishes")
    return wrong
