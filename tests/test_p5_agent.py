import asyncio

from backend.config import Settings
from backend.genie_agent import DeterministicProvider, GenieAgent, _normalize_intent


def test_deterministic_provider_preserves_strict_budget_and_allergen() -> None:
    intent = asyncio.run(DeterministicProvider().extract("spicy biryani under ₹400, no peanuts", {}))
    assert intent["budget"] == 399
    assert intent["allergens"] == ["peanut"]
    assert intent["spicy"] is True


def test_agent_normalization_does_not_double_apply_strict_budget() -> None:
    provider_intent = asyncio.run(DeterministicProvider().extract("paneer under ₹400", {}))
    normalized = _normalize_intent(provider_intent, "paneer under ₹400")
    assert normalized.budget == 399


def test_langgraph_asks_one_question_for_vague_request() -> None:
    settings = Settings(app_env="test", genie_provider="deterministic")
    agent = GenieAgent(
        settings,
        token="not-used-for-clarification",
        profile={"user_id": "user-1", "diet": "veg", "allergens": [], "city": "Bengaluru"},
        checkpoint={"phase": "discovering"},
        emit=lambda *_: None,
    )
    result = asyncio.run(
        agent.run(
            thread_id="thread-1",
            turn_sequence=1,
            text="something nice",
            request_id="request-1",
            history=[],
        )
    )
    events = result["events"]
    text_events = [event for event in events if event["kind"] == "assistant_text_delta"]
    assert len(text_events) == 1
    assert "What would you like" in text_events[0]["data"]["text"]
    assert result["checkpoint"]["phase"] == "discovering"
    assert all("confirmation" not in event["data"] for event in events)
