import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from backend.config import Settings
from backend.genie_agent import (
    DeterministicProvider,
    ExecutionFenceError,
    GenieAgent,
    MCPToolClient,
    OpenAICompatibleProvider,
    ProviderConfigurationError,
    ProviderFailure,
    _explicit_policy_conflict,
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


def test_normalization_preserves_user_references_and_hard_constraints() -> None:
    intent = _normalize_intent(
        {"operation": "add", "query": "biryani", "quantity": 1, "allergens": []},
        "Please get paneer tikka from Spice House 7 for two, under ₹400, no peanuts, within 30 minutes",
    )
    assert intent.query == "paneer tikka"
    assert intent.dish_reference == "paneer tikka"
    assert intent.restaurant_reference == "Spice House 7"
    assert intent.quantity == 2
    assert intent.budget == 399
    assert intent.max_eta_minutes == 30
    assert intent.allergens == ["peanut"]


def test_normalization_keeps_cuisine_discovery_distinct_from_dish_search() -> None:
    intent = _normalize_intent(
        {"operation": "search", "query": None, "dish_reference": None, "allergens": []},
        "show me Chinese restaurants",
    )
    assert intent.cuisine == "chinese"
    assert intent.query is None
    assert intent.dish_reference is None


def test_profile_conflict_is_explained_without_mcp_mutation() -> None:
    settings = Settings(app_env="test", genie_provider="deterministic")
    agent = GenieAgent(
        settings,
        token="not-used-for-conflict",
        profile={"user_id": "user-1", "diet": "veg", "allergens": [], "city": "Bengaluru"},
        checkpoint={"phase": "discovering"},
        emit=lambda *_: None,
    )
    result = asyncio.run(
        agent.run(
            thread_id="thread-conflict",
            turn_sequence=1,
            text="order chicken from a restaurant",
            request_id="request-conflict",
            history=[],
        )
    )
    events = result["events"]
    assert not any(event["kind"] == "tool_call_start" for event in events)
    text = " ".join(event["data"]["text"] for event in events if event["kind"] == "assistant_text_delta")
    assert "chicken" in text and "vegetarian" in text


def test_profile_allergen_exclusion_is_not_misclassified_as_a_conflict() -> None:
    safe = _normalize_intent(
        {"operation": "add", "query": None, "allergens": []},
        "order something with no peanuts",
        {"diet": "veg", "allergens": ["peanut"]},
    )
    assert safe.allergens == ["peanut"]


def test_grounding_keeps_dish_quantity_and_constraints_separate_from_provider_noise() -> None:
    intent = _normalize_intent(
        {
            "operation": "add",
            "query": "unrelated salad",
            "dish_reference": "unrelated salad",
            "quantity": 1,
            "budget": 999,
        },
        "Please order two spicy Chinese noodles under ₹300, within 30 minutes",
    )
    assert intent.query == "Chinese noodles"
    assert intent.dish_reference == "Chinese noodles"
    assert intent.quantity == 2
    assert intent.cuisine == "chinese"
    assert intent.budget == 299
    assert intent.max_eta_minutes == 30
    assert intent.spicy is True


def test_eta_is_not_interpreted_as_a_budget() -> None:
    intent = _normalize_intent(
        {"operation": "add", "query": "paneer", "budget": 999},
        "Get paneer within 30 minutes",
    )
    assert intent.max_eta_minutes == 30
    assert intent.budget == 999


def test_policy_conflicts_are_negation_aware_and_catalogue_grounded() -> None:
    profile = {"diet": "veg", "allergens": ["peanut"]}
    assert _explicit_policy_conflict("order something with no peanuts", {}, profile) is None
    assert _explicit_policy_conflict("I am allergic to peanuts, find a safe dish", {}, profile) is None
    assert _explicit_policy_conflict("order peanut curry", {}, profile) is not None
    assert _explicit_policy_conflict("order chicken", {}, profile) is not None
    assert _explicit_policy_conflict("order a vegetarian dish", {}, {"diet": "nonveg", "allergens": []}) is None


def test_material_unresolved_reference_never_becomes_add() -> None:
    intent = _normalize_intent(
        {"operation": "clarify", "allergens": [], "budget": 299, "unresolved_fields": ["dish_reference"]},
        "Could you find something fiery below 300 rupees?",
    )
    assert intent.operation == "clarify"
    assert intent.unresolved_fields == ["dish_reference"]


def test_grounding_preserves_valid_provider_reference_but_not_noise() -> None:
    valid = _normalize_intent(
        {"operation": "add", "query": "paneer", "dish_reference": "paneer", "unresolved_fields": ["dish_reference"]},
        "Please order paneer tikka",
    )
    assert valid.query == "paneer tikka"
    assert valid.unresolved_fields == []
    noisy = _normalize_intent(
        {"operation": "add", "query": "unrelated salad", "unresolved_fields": ["dish_reference"]},
        "Please order something spicy",
    )
    assert noisy.query is None
    assert noisy.unresolved_fields == ["dish_reference"]


def test_grounding_does_not_drop_explicit_dish_specificity() -> None:
    intent = _normalize_intent(
        {"operation": "add", "query": "paneer", "dish_reference": "paneer"},
        "Please order chilli paneer tikka",
    )
    assert intent.query == "chilli paneer tikka"
    assert intent.dish_reference == "chilli paneer tikka"


def test_budget_eta_and_spice_negations_do_not_create_constraints() -> None:
    intent = _normalize_intent(
        {"operation": "add", "query": "paneer", "budget": 500, "spicy": True},
        "Please order paneer, not under 300, not within 30 minutes, not spicy",
    )
    assert intent.budget == 500
    assert intent.max_eta_minutes is None
    assert intent.spicy is False
    assert intent.less_spicy is True


def test_named_restaurant_routes_through_restaurant_and_menu_mcp_calls(monkeypatch) -> None:
    calls: list[tuple[str, dict]] = []

    class FakeStream:
        async def __aenter__(self):
            return None, None, None

        async def __aexit__(self, *_args):
            return None

    class FakeSession:
        def __init__(self, *_args):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def initialize(self):
            return None

        async def list_tools(self):
            names = {
                "search_restaurants", "get_menu", "search_dishes", "add_to_cart", "view_cart",
                "preview_order", "place_order", "track_order", "cancel_order",
                "update_cart_budget", "revise_cart_constraints",
            }
            return SimpleNamespace(tools=[SimpleNamespace(name=name) for name in names])

        async def call_tool(self, name, arguments):
            calls.append((name, arguments))
            if name == "search_restaurants":
                return SimpleNamespace(
                    structuredContent={"items": [{"id": "R7", "name": "Spice House 7"}]}, isError=False
                )
            if name == "get_menu":
                return SimpleNamespace(
                    structuredContent={
                        "items": [{"id": "D7", "name": "Paneer Tikka", "price": 250}],
                        "cart_version": 1,
                    },
                    isError=False,
                )
            if name == "search_dishes":
                return SimpleNamespace(
                    structuredContent={
                        "items": [
                            {
                                "dish": {
                                    "id": "D7",
                                    "name": "Paneer Tikka",
                                    "restaurant_id": "R7",
                                    "veg_type": "veg",
                                    "jain_friendly": True,
                                    "allergens": [],
                                }
                            }
                        ],
                        "cart_version": 1,
                    },
                    isError=False,
                )
            if name == "add_to_cart":
                return SimpleNamespace(
                    structuredContent={
                        "version": 2,
                        "items": [{"dish_id": "D7", "quantity": 1, "name": "Paneer Tikka"}],
                    },
                    isError=False,
                )
            if name == "view_cart":
                return SimpleNamespace(structuredContent={"version": 1, "items": []}, isError=False)
            return SimpleNamespace(structuredContent={}, isError=False)

    monkeypatch.setattr("backend.genie_agent.streamable_http_client", lambda *_args, **_kwargs: FakeStream())
    monkeypatch.setattr("backend.genie_agent.ClientSession", FakeSession)
    settings = Settings(app_env="test", genie_provider="deterministic")
    agent = GenieAgent(
        settings,
        token="mcp-test-token",
        profile={"user_id": "user-1", "diet": "veg", "allergens": [], "city": "Bengaluru"},
        checkpoint={"phase": "discovering"},
        emit=lambda *_: None,
    )
    result = asyncio.run(
        agent.run(
            thread_id="thread-restaurant",
            turn_sequence=1,
            text="order paneer tikka from Spice House 7",
            request_id="request-restaurant",
            history=[],
        )
    )
    names = [name for name, _ in calls]
    assert names[:4] == ["search_restaurants", "get_menu", "search_dishes", "add_to_cart"]
    assert calls[1][1]["query"] == "paneer tikka"
    assert calls[2][1]["quantity"] == 1
    assert calls[3][1]["expected_version"] == 1
    recommendations = [event for event in result["events"] if event["kind"] == "assistant_recommendation"]
    assert recommendations and recommendations[-1]["data"]["items"][0]["id"] == "D7"
    assert recommendations[-1]["data"]["text"]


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


def test_nvidia_provider_sends_thinking_flag_and_discards_reasoning(monkeypatch) -> None:
    calls: list[dict] = []

    class FakeResponse:
        status_code = 200
        headers = httpx.Headers()

        def json(self):
            return {
                "model": "qwen/qwen4-35b-a3b",
                "usage": {"prompt_tokens": 12, "completion_tokens": 8},
                    "choices": [
                        {
                            "message": {
                                "content": (
                                    '<think>private chain of thought</think>{"operation":"search",'
                                    '"query":"dosa"}'
                                )
                            }
                        }
                    ],
            }

        def raise_for_status(self):
            return None

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url, *, headers, json):
            del headers
            calls.append(json)
            return FakeResponse()

    monkeypatch.setattr("backend.genie_agent.httpx.AsyncClient", FakeClient)
    settings = Settings(
        app_env="test",
        genie_provider="openai_compatible",
        genie_model="qwen/qwen4-35b-a3b",
        genie_api_base_url="https://integrate.api.nvidia.com/v1",
        nvidia_api_key="test-nvidia-key",
    )
    provider = OpenAICompatibleProvider(settings)
    result = asyncio.run(provider.extract("find dosa", {}))
    assert result["query"] == "dosa"
    assert "private chain of thought" not in str(result)
    assert calls[0]["chat_template_kwargs"] == {"enable_thinking": True}
    assert "include_reasoning" not in calls[0]
    assert calls[0]["max_tokens"] == 800
    assert calls[0]["response_format"] == {"type": "json_object"}
    assert provider.telemetry.response_model == "qwen/qwen4-35b-a3b"
    assert provider.telemetry.input_tokens == 12
    assert provider.telemetry.output_tokens == 8


def test_nemotron_provider_disables_thinking_and_sends_schema(monkeypatch) -> None:
    calls: list[dict] = []

    class FakeResponse:
        status_code = 200
        headers = httpx.Headers()

        def json(self):
            return {
                "model": "nvidia/nemotron-3.5-lightning-30b-a3b",
                "usage": {"prompt_tokens": 3, "completion_tokens": 4},
                "choices": [{"message": {"content": '{"operation":"search","query":"idli"}'}}],
            }

        def raise_for_status(self):
            return None

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url, *, headers, json):
            del headers
            calls.append(json)
            return FakeResponse()

    monkeypatch.setattr("backend.genie_agent.httpx.AsyncClient", FakeClient)
    provider = OpenAICompatibleProvider(
        Settings(
            app_env="test",
            genie_provider="openai_compatible",
            genie_model="openai/gpt-oss-120b",
            nvidia_model="nvidia/nemotron-3.5-lightning-30b-a3b",
            genie_api_base_url="https://integrate.api.nvidia.com/v1",
            nvidia_api_key="test-nvidia-key",
        )
    )
    result = asyncio.run(provider.extract("find idli", {}))
    assert result["query"] == "idli"
    assert provider.model == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert calls[0]["chat_template_kwargs"] == {"enable_thinking": False}
    assert calls[0]["max_tokens"] == 2048
    # json_object mode carries no schema, so the prompt must state it.
    system_prompt = calls[0]["messages"][0]["content"]
    for name in OpenAICompatibleProvider._schema()["properties"]:
        assert f'"{name}"' in system_prompt
    assert "never null" in system_prompt


def test_nvidia_stream_probe_assembles_split_content_deltas() -> None:
    from scripts.nvidia_qualification_smoke import _stream_has_json_object

    def stream(*deltas: dict) -> bytes:
        events = [f"data: {json.dumps({'choices': [{'index': 0, 'delta': delta}]})}\n\n" for delta in deltas]
        return ("".join(events) + "data: [DONE]\n\n").encode()

    assert _stream_has_json_object(stream({"content": '{"o'}, {"content": 'k": true}'}))
    assert _stream_has_json_object(stream({"content": "<think>{x}</think>"}, {"content": '{"ok": true}'}))
    assert not _stream_has_json_object(stream({"reasoning_content": '{"ok": true}'}))
    assert not _stream_has_json_object(stream({"content": '{"ok":'}))


def test_nvidia_credentials_require_exact_https_hostname() -> None:
    settings = Settings(
        app_env="test",
        genie_provider="openai_compatible",
        genie_api_base_url="https://integrate.api.nvidia.com.evil.example/v1",
        genie_api_key="groq-key",
        nvidia_api_key="nvidia-key",
    )
    provider = OpenAICompatibleProvider(settings)
    assert provider.is_nvidia is False
    assert provider.api_key.get_secret_value() == "groq-key"
    assert provider.telemetry.endpoint_host == "integrate.api.nvidia.com.evil.example"

    with pytest.raises(ProviderConfigurationError, match="must use HTTPS"):
        OpenAICompatibleProvider(
            Settings(
                app_env="test",
                genie_provider="openai_compatible",
                genie_api_base_url="http://integrate.api.nvidia.com/v1",
                nvidia_api_key="nvidia-key",
            )
        )


def test_provider_does_not_retry_before_a_long_upstream_reset(monkeypatch) -> None:
    calls = 0

    class FakeClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, _url, **_kwargs):
            nonlocal calls
            calls += 1
            return httpx.Response(
                429,
                headers={"x-ratelimit-reset-requests": str(time.time() + 60)},
                request=httpx.Request("POST", _url),
            )

    monkeypatch.setattr("backend.genie_agent.httpx.AsyncClient", FakeClient)
    settings = Settings(
        app_env="test",
        genie_provider="openai_compatible",
        genie_model="qwen/qwen4-35b-a3b",
        genie_api_base_url="https://integrate.api.nvidia.com/v1",
        nvidia_api_key="test-nvidia-key",
        genie_provider_max_retries=2,
        genie_provider_max_sleep_seconds=1,
    )
    provider = OpenAICompatibleProvider(settings)
    with pytest.raises(ProviderFailure):
        asyncio.run(provider.extract("find a safe dosa", {}))
    assert calls == 1
    assert provider.telemetry.retry_count == 0
    assert provider.telemetry.failure_code == "UPSTREAM_RESET_WINDOW"


def test_provider_records_latency_for_network_failures(monkeypatch) -> None:
    class FailingClient:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, **_kwargs):
            # Longer than the ~16 ms Windows clock tick, so elapsed time is never 0.
            await asyncio.sleep(0.03)
            raise httpx.ConnectError("unreachable", request=httpx.Request("POST", url))

    monkeypatch.setattr("backend.genie_agent.httpx.AsyncClient", FailingClient)
    provider = OpenAICompatibleProvider(
        Settings(
            app_env="test",
            genie_provider="openai_compatible",
            genie_api_base_url="https://integrate.api.nvidia.com/v1",
            nvidia_api_key="test-nvidia-key",
            genie_provider_max_retries=0,
        )
    )
    with pytest.raises(ProviderFailure):
        asyncio.run(provider.extract("find a safe dosa", {}))
    assert provider.telemetry.latency_ms > 0
    assert provider.telemetry.failure_code == "UPSTREAM_NETWORK_ERROR"
