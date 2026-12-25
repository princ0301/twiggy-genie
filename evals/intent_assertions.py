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
    # Wording of the stated cap; ``budget`` itself is always the largest payable total.
    "budget_inclusive": False,
    "max_eta_minutes": None,
    "min_spice": None,
    "max_spice": None,
    "spicy": False,
    "less_spicy": False,
    "more_spicy": False,
    "quantity": None,
    "recommendation_count": None,
    "unresolved_fields": [],
}


# Fixed by the operation that was accepted, so a contradiction always fails.
OPERATION_FIELDS: dict[str, tuple[str | None, bool]] = {
    # operation: (quantity_operation, browse_only)
    "search": (None, True),
    "add": ("add", False),
    "set_quantity": ("set", False),
    "remove": ("remove", False),
    "replace": (None, False),
    "clarify": (None, False),
    "checkout": (None, False),
    "constraint_revision": (None, False),
    "budget_override": (None, False),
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
            "less_spicy": True,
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
            "less_spicy": True,
            "allergens": ["peanut"],
            "budget": 500,
            "budget_inclusive": True,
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
    IntentCase(
        "decimal_strict_cap_and_spice_ceiling",
        "Order a veg thali that costs below \u20b9249.50, with a spice level under 3",
        {
            "operation": "add",
            "dish_reference": {"veg thali", "thali"},
            "diet": {None, "veg"},
            "budget": 249,
            "max_spice": 2,
        },
    ),
    IntentCase(
        "spice_range",
        "Look up some prawn curries whose spice level is between 2 and 4",
        {"dish_reference": {"prawn curries", "prawn curry"}, "min_spice": 2, "max_spice": 4},
    ),
    IntentCase(
        "negated_spice_advice",
        "What would you suggest for lunch that isn't spicy? Maybe a biryani, but don't order anything.",
        {"dish_reference": "biryani", "cuisine": {None, "biryani"}, "max_spice": 2, "less_spicy": True},
    ),
    IntentCase(
        "additive_quantity",
        "Could I have 3 more plain dosas please",
        {"operation": "add", "dish_reference": {"plain dosas", "plain dosa"}, "quantity": 3},
    ),
    IntentCase(
        "absolute_quantity",
        "Change the number of garlic naans to 5",
        {"operation": "set_quantity", "dish_reference": {"garlic naans", "garlic naan", None}, "quantity": 5},
    ),
    IntentCase(
        "partial_removal",
        "Take away 1 of the paneer tikkas",
        {"operation": "remove", "dish_reference": {"paneer tikkas", "paneer tikka", None}, "quantity": 1},
    ),
    IntentCase(
        "comparative_swap",
        "That's too much heat for me, swap it for something less spicy",
        {"operation": "replace", "less_spicy": True},
    ),
    IntentCase(
        "browse_only_question",
        "Which South Indian dishes do you have for no more than Rs 300?",
        {"cuisine": "south indian", "budget": 300, "budget_inclusive": True},
    ),
)


def check_intent(expected: dict[str, Any], intent: dict[str, Any]) -> list[str]:
    """Return one failure per field that differs from the hand-written truth."""

    expected = dict(expected)
    # The catalogue is searched with ``query``, so it must name the same dish.
    expected.setdefault("query", expected.get("dish_reference"))
    quantity_operation, browse_only = OPERATION_FIELDS.get(str(intent.get("operation")), (None, False))
    expected.setdefault("quantity_operation", quantity_operation)
    expected.setdefault("browse_only", browse_only)
    failures: list[str] = []
    for name in (*CHECKED_FIELDS, "query", "quantity_operation", "browse_only"):
        want = expected.get(name, CHECKED_FIELDS.get(name))
        got = intent.get(name)
        if isinstance(got, str) and name in {"dish_reference", "query", "cuisine"}:
            got = got.casefold()
        if isinstance(got, list):
            got = sorted(got)
        # ``True == 1`` in Python; a flag is never a count.
        same_kind = isinstance(got, bool) == isinstance(want, bool)
        matches = got in want if isinstance(want, set) else got == want and same_kind
        if not matches:
            shown = sorted(want, key=str) if isinstance(want, set) else want
            failures.append(f"{name}: expected {shown!r}, got {got!r}")
    if intent.get("dish_reference") != intent.get("query"):
        failures.append("query: differs from dish_reference")
    return failures
