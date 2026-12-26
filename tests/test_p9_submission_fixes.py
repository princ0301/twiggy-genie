"""Focused regressions for the final submission fixes."""

import pytest

from backend.genie_agent import _normalize_intent, _only_lists_allergens, _text_allergens
from backend.schemas import AddressCreate


def test_supported_city_is_context_not_a_catalogue_query() -> None:
    intent = _normalize_intent(
        {"operation": "search", "query": "Bengaluru", "dish_reference": "Bengaluru"},
        "find food in Bengaluru",
    )
    assert intent.city == "Bengaluru"
    assert intent.query is None and intent.dish_reference is None

    restaurant_intent = _normalize_intent(
        {"operation": "search", "restaurant_reference": "Bengaluru"},
        "find restaurants in Bengaluru",
    )
    assert restaurant_intent.restaurant_reference is None


def test_per_item_budget_scales_to_projected_cart_total() -> None:
    intent = _normalize_intent(
        {"operation": "add", "query": "masala dosa", "quantity": 2},
        "add two masala dosas at ₹300 per item",
    )
    assert intent.quantity == 2
    assert intent.budget == 600


def test_explicit_budget_increase_becomes_an_approved_revision() -> None:
    intent = _normalize_intent(
        {"operation": "set_quantity", "query": "masala dosa", "quantity": 2},
        "make it two and increase my budget to ₹600",
    )
    assert intent.operation == "constraint_revision"
    assert intent.explicit_constraint_revision is True
    assert intent.budget == 600


def test_plural_allergens_are_normalized_and_remain_a_clarification_answer() -> None:
    assert _text_allergens("no peanuts or eggs please") == ["egg", "peanut"]
    assert _only_lists_allergens("no peanuts or eggs please") is True


def test_structured_address_does_not_require_manual_coordinates() -> None:
    address = AddressCreate(
        label="Home",
        recipient_name="Asha Rao",
        mobile_number="9876543210",
        house_flat_number="12B",
        building_society_name="Lake View Apartments",
        street_locality="Indiranagar",
        landmark="Near Metro",
        city="Bengaluru",
        state="Karnataka",
        postal_code="560038",
    )
    assert address.lat is None and address.lng is None and address.address_text is None

    with pytest.raises(ValueError, match="six digits|6 characters"):
        AddressCreate(
            label="Home",
            recipient_name="Asha Rao",
            mobile_number="9876543210",
            house_flat_number="12B",
            building_society_name="Lake View Apartments",
            street_locality="Indiranagar",
            city="Bengaluru",
            state="Karnataka",
            postal_code="56003",
        )

    with pytest.raises(ValueError, match="state must match"):
        AddressCreate(
            label="Home",
            recipient_name="Asha Rao",
            mobile_number="9876543210",
            house_flat_number="12B",
            building_society_name="Lake View Apartments",
            street_locality="Indiranagar",
            city="Bengaluru",
            state="Maharashtra",
            postal_code="560038",
        )
