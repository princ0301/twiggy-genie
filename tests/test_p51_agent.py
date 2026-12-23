import asyncio

import pytest
from pydantic import ValidationError

from backend.genie_agent import DeterministicProvider, _normalize_intent


def extract(text: str) -> dict:
    return asyncio.run(DeterministicProvider().extract(text, {}))


def test_typed_operations_cover_multi_turn_edits_and_browse_without_mutation() -> None:
    assert extract("make it two")["operation"] == "set_quantity"
    assert extract("make it two")["quantity_operation"] == "set"
    assert extract("add two more")["quantity_operation"] == "add"
    assert extract("remove that")["operation"] == "remove"
    assert extract("show me Chinese restaurants")["operation"] == "search"


def test_budget_bounds_are_deterministically_normalized() -> None:
    assert extract("paneer under ₹400")["budget"] == 399
    assert extract("paneer maximum ₹400")["budget"] == 400
    assert extract("within 30 minutes")["operation"] == "add"


def test_provider_output_rejects_unknown_fields_and_invalid_allergens() -> None:
    with pytest.raises(ValidationError):
        _normalize_intent({"operation": "add", "unexpected": "place this"})
    with pytest.raises(ValidationError):
        _normalize_intent({"operation": "add", "allergens": ["mystery_allergen"]})


def test_provider_aliases_are_normalized_at_trusted_boundary() -> None:
    assert _normalize_intent({"operation": "order"}).operation == "add"
    assert _normalize_intent({"operation": "place"}).operation == "checkout"
    normalized = _normalize_intent(
        {"operation": "add", "item": "paneer", "max_price": 400, "exclude_allergens": ["peanuts"]},
        "paneer under ₹400, no peanuts",
    )
    assert normalized.query == "paneer"
    assert normalized.budget == 399
    assert normalized.allergens == ["peanut"]
