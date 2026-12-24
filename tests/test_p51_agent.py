import asyncio

import pytest
from pydantic import ValidationError

from backend.genie_agent import (
    DeterministicProvider,
    ExecutionFenceError,
    MCPToolClient,
    _normalize_intent,
    mutation_request_id,
)


def extract(text: str) -> dict:
    return asyncio.run(DeterministicProvider().extract(text, {}))


def test_typed_operations_cover_multi_turn_edits_and_browse_without_mutation() -> None:
    assert extract("make it two")["operation"] == "set_quantity"
    assert extract("make it two")["quantity_operation"] == "set"
    assert extract("add two more")["quantity_operation"] == "add"
    assert extract("remove that")["operation"] == "remove"
    assert extract("show me Chinese restaurants")["operation"] == "search"
    assert extract("find paneer")["operation"] == "search"
    assert extract("checkout")["operation"] == "checkout"


def test_checkout_and_revision_intents_are_explicit_operations() -> None:
    assert extract("raise my budget limit to 1000")["operation"] == "budget_override"
    assert extract("change the delivery ETA limit to 30 minutes")["operation"] == "constraint_revision"
    assert extract("raise my budget limit to 1000")["budget"] == 1000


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


def test_cart_mutation_key_is_stable_across_interrupted_turn_retries() -> None:
    assert mutation_request_id("thread-1", "request-1") == mutation_request_id("thread-1", "request-1")
    assert mutation_request_id("thread-1", "request-1") != mutation_request_id("thread-1", "request-2")


def test_mcp_tool_client_rejects_a_stale_execution_before_calling_transport() -> None:
    calls = 0

    async def reject() -> None:
        raise ExecutionFenceError("superseded")

    class NeverCalledSession:
        async def call_tool(self, *_args, **_kwargs):
            nonlocal calls
            calls += 1
            return None

    client = MCPToolClient("token", emit=lambda *_: None, assert_execution_fence=reject)
    with pytest.raises(ExecutionFenceError):
        asyncio.run(client.call(NeverCalledSession(), "add_to_cart", {"dish_id": "dish"}))
    assert calls == 0
