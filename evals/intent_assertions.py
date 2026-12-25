"""Independent expectations for live intent extraction.

Expected values are written by hand from the request text. This module must not
import agent parsing helpers: sharing them would let one bug satisfy itself.
Every hard filter is compared exactly, including the ones the user did *not*
state, so both dropped and invented constraints fail.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Fields that filter, cap or mutate. An unstated one must be absent.
CHECKED_FIELDS: dict[str, Any] = {
    "operation": "search",
    "dish_reference": None,
    "restaurant_reference": None,
    "cuisine": None,
    "city": None,
    "diet": None,
    "allergens": [],
    "budget": None,
    "max_eta_minutes": None,
    "min_spice": None,
    "max_spice": None,
    "spicy": False,
    "quantity": None,
    "recommendation_count": None,
    "unresolved_fields": [],
}


@dataclass(frozen=True)
class IntentCase:
    name: str
    request: str
    expected: dict[str, Any] = field(default_factory=dict)


# "under N" is strict, so the largest acceptable total is N - 1.
QUALIFICATION_CASES: tuple[IntentCase, ...] = (
    IntentCase(
        "cuisine_diet_budget_eta",
        "Find a South Indian breakfast under INR 450 that arrives within 35 minutes, vegetarian and without dairy.",
        {"cuisine": "south indian", "diet": "veg", "allergens": ["dairy"], "budget": 449, "max_eta_minutes": 35},
    ),
    IntentCase(
        "diet_mild_city",
        "I want a Jain-friendly chilli paneer dish with mild spice under INR 600 in Bengaluru.",
        {
            "operation": {"search", "add"},
            "dish_reference": "chilli paneer",
            "diet": "jain",
            "max_spice": 2,
            "budget": 599,
            "city": "Bengaluru",
        },
    ),
    IntentCase(
        "option_count_not_quantity",
        "Suggest two egg fried rice options in Chennai, but exclude shellfish and keep the total below INR 900.",
        {
            "dish_reference": "egg fried rice",
            "recommendation_count": 2,
            "allergens": ["shellfish"],
            "budget": 899,
            "city": "Chennai",
        },
    ),
    IntentCase(
        "grouped_digits_and_free_from",
        "Could you recommend three masala dosa choices in Pune that are gluten-free and cost less than Rs 1,200?",
        {
            "dish_reference": "masala dosa",
            "recommendation_count": 3,
            "allergens": ["gluten"],
            "budget": 1199,
            "city": "Pune",
        },
    ),
    IntentCase(
        "inclusive_cap",
        "We're in Hyderabad and fancy some not too spicy kadai paneer, at most 500 rupees, avoid peanuts",
        {
            "operation": {"search", "add"},
            "dish_reference": "kadai paneer",
            "max_spice": 3,
            "allergens": ["peanut"],
            "budget": 500,
            "city": "Hyderabad",
        },
    ),
    IntentCase(
        "cart_quantity",
        "Please add 2 plates of veg hakka noodles, no soy",
        {
            "operation": "add",
            "dish_reference": {"veg hakka noodles", "hakka noodles"},
            # "veg" may be read as a diet; the stricter reading is acceptable.
            "diet": {None, "veg"},
            "quantity": 2,
            "allergens": ["soy"],
        },
    ),
)


def check_intent(expected: dict[str, Any], intent: dict[str, Any]) -> list[str]:
    """Return one failure per field that differs from the hand-written truth."""

    failures: list[str] = []
    for name, default in CHECKED_FIELDS.items():
        want = expected.get(name, default)
        got = intent.get(name)
        if isinstance(got, str) and name in {"dish_reference", "cuisine"}:
            got = got.casefold()
        if isinstance(got, list):
            got = sorted(got)
        matches = got in want if isinstance(want, set) else got == want
        if not matches:
            shown = sorted(want, key=str) if isinstance(want, set) else want
            failures.append(f"{name}: expected {shown!r}, got {got!r}")
    return failures
