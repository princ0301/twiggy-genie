"""Bounded LangGraph orchestration for the native Genie web agent.

The graph owns conversation state and natural-language extraction, but every
commerce read/write crosses the authenticated official MCP client.  The model
provider is intentionally replaceable; deterministic extraction is available
only for local/CI verification and production requires an OpenAI-compatible
provider configured through server-side environment variables.
"""

# ruff: noqa: E501

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, TypedDict, cast

import httpx

try:
    from langgraph.graph import END, START, StateGraph
except ImportError:  # pragma: no cover - only used in constrained local sandboxes
    START = "__start__"
    END = "__end__"

    class _FallbackGraph:
        def __init__(self, nodes):
            self.nodes = nodes

        async def ainvoke(self, state):
            for name in ("extract", "act", "finalize"):
                state = await self.nodes[name](state)
            return state

    class StateGraph:  # type: ignore[no-redef]
        def __init__(self, _state_type):
            self.nodes = {}

        def add_node(self, name, fn):
            self.nodes[name] = fn

        def add_edge(self, *_args):
            return None

        def compile(self):
            return _FallbackGraph(self.nodes)


from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from backend.config import Settings

EVENT_KINDS = {
    "turn_start",
    "assistant_text_delta",
    "tool_call_start",
    "tool_result",
    "cart_update",
    "preview_ready",
    "approval_required",
    "high_value_approval_required",
    "order_status",
    "recoverable_error",
    "turn_complete",
}


class AgentState(TypedDict, total=False):
    user_id: str
    thread_id: str
    turn_sequence: int
    request_id: str
    text: str
    history: list[dict[str, str]]
    profile: dict[str, Any]
    checkpoint: dict[str, Any]
    intent: dict[str, Any]
    events: list[dict[str, Any]]
    pending_confirmation: str | None
    last_order_id: str | None
    result_text: str
    tool_calls: int
    model_calls: int
    provider: str
    model: str
    latency_ms: int


class ProviderConfigurationError(RuntimeError):
    pass


class ProviderFailure(RuntimeError):
    pass


class DeterministicProvider:
    name = "deterministic"
    model = "deterministic-v1"

    async def extract(self, text: str, state: AgentState) -> dict[str, Any]:
        del state
        lower = text.lower().strip()
        quantity = None
        quantity_match = re.search(r"\b(?:make it|for|x)\s*(\d{1,2})\b", lower)
        if quantity_match:
            quantity = int(quantity_match.group(1))
        elif re.search(r"\b(two|2)\b", lower):
            quantity = 2
        budget = None
        budget_match = re.search(r"(?:under|below|less than|max(?:imum)?)[^\d₹]*₹?\s*(\d+)", lower)
        if budget_match:
            # “under” and “less than” are strict bounds.
            budget = max(0, int(budget_match.group(1)) - 1)
        allergens = []
        for match in re.finditer(r"(?:no|without|allergic to)\s+([a-z_ ]+?)(?=\s+(?:under|and)|[,!.]|$)", lower):
            value = match.group(1).strip().replace(" ", "_").removesuffix("s")
            if value in {"peanut", "dairy", "gluten", "soy", "tree_nut", "egg", "shellfish"}:
                allergens.append(value)
        diet = None
        for candidate in ("jain", "eggetarian", "nonveg", "non-veg", "vegetarian", "veg"):
            if candidate in lower:
                diet = {"vegetarian": "veg", "non-veg": "nonveg"}.get(candidate, candidate)
                break
        cuisine = next(
            (
                value
                for value in ("chinese", "north indian", "south indian", "biryani", "dessert", "healthy")
                if value in lower
            ),
            None,
        )
        query = next(
            (
                value
                for value in ("biryani", "paneer", "fried rice", "curry", "dosa", "dessert", "noodles", "pizza")
                if value in lower
            ),
            None,
        )
        if "less spicy" in lower:
            operation = "replace"
        elif any(word in lower for word in ("where is", "track", "status")):
            operation = "track"
        elif "cancel" in lower:
            operation = "cancel"
        elif lower in {"yes", "y", "confirm", "place it", "go ahead", "checkout"} or "place it" in lower:
            operation = "place"
        elif lower in {"no", "n", "decline"}:
            operation = "decline"
        elif "make it" in lower and quantity is None:
            operation = "clarify"
        else:
            operation = "order"
        return {
            "operation": operation,
            "quantity": quantity,
            "budget": budget,
            "allergens": allergens,
            "diet": diet,
            "cuisine": cuisine,
            "query": query,
            "spicy": "spicy" in lower and "less spicy" not in lower,
            "less_spicy": "less spicy" in lower,
            "usual": "usual" in lower,
        }


class OpenAICompatibleProvider:
    name = "openai_compatible"

    def __init__(self, settings: Settings):
        api_key = settings.genie_api_key
        if not api_key:
            raise ProviderConfigurationError("GENIE_API_KEY is not configured for the production provider.")
        self.settings = settings
        self.model = settings.genie_model
        self.api_key = api_key

    async def extract(self, text: str, state: AgentState) -> dict[str, Any]:
        schema = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "operation": {"type": "string", "enum": ["order", "place", "decline", "track", "cancel", "clarify"]},
                "quantity": {"type": ["integer", "null"]},
                "budget": {"type": ["integer", "null"]},
                "allergens": {"type": "array", "items": {"type": "string"}},
                "diet": {"type": ["string", "null"]},
                "cuisine": {"type": ["string", "null"]},
                "query": {"type": ["string", "null"]},
                "spicy": {"type": "boolean"},
                "less_spicy": {"type": "boolean"},
                "usual": {"type": "boolean"},
            },
            "required": [
                "operation",
                "quantity",
                "budget",
                "allergens",
                "diet",
                "cuisine",
                "query",
                "spicy",
                "less_spicy",
                "usual",
            ],
        }
        messages = [
            {
                "role": "system",
                "content": "Extract food ordering intent as JSON. Never approve, place, or relax safety constraints. Use null when absent.",
            },
            *state.get("history", [])[-8:],
            {"role": "user", "content": text},
        ]
        url = f"{self.settings.genie_api_base_url.rstrip('/')}/chat/completions"
        try:
            async with httpx.AsyncClient(timeout=self.settings.genie_request_timeout_seconds) as client:
                response = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {self.api_key.get_secret_value()}"},
                    json={
                        "model": self.model,
                        "temperature": 0,
                        "messages": messages,
                        "response_format": {"type": "json_schema", "json_schema": {"name": "intent", "schema": schema}},
                    },
                )
                response.raise_for_status()
                body = response.json()
                content = body["choices"][0]["message"]["content"]
                value = json.loads(content)
                if not isinstance(value, dict):
                    raise ValueError("provider intent is not an object")
                return value
        except (httpx.HTTPError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ProviderFailure("The configured language provider could not produce a valid intent.") from exc


@dataclass
class ToolFailure(RuntimeError):
    code: str
    message: str
    details: dict[str, Any]


def _tool_payload(result: Any) -> Any:
    structured = getattr(result, "structuredContent", None)
    if structured is not None:
        return structured
    content = getattr(result, "content", []) or []
    for item in content:
        text = getattr(item, "text", None)
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"text": text}
    return {}


class MCPToolClient:
    def __init__(self, url: str, token: str, *, emit):
        self.url = url
        self.token = token
        self.emit = emit
        self.calls = 0

    async def call(self, session: ClientSession, name: str, arguments: dict[str, Any]) -> Any:
        self.calls += 1
        if self.calls > 12:
            raise ToolFailure("TOOL_LIMIT", "This turn reached its safe tool-call limit.", {})
        started = time.perf_counter()
        safe_args = {
            key: value for key, value in arguments.items() if key not in {"confirmation_id", "ack", "high_value_ack"}
        }
        self.emit("tool_call_start", {"name": name, "arguments": safe_args, "call_id": str(uuid.uuid4())})
        try:
            result = await session.call_tool(name, arguments)
            payload = _tool_payload(result)
            if getattr(result, "isError", False):
                error = payload.get("error", {}) if isinstance(payload, dict) else {}
                raise ToolFailure(
                    str(error.get("code", "MCP_ERROR")),
                    str(error.get("message", "Tool failed.")),
                    error.get("details", {}),
                )
            elapsed = round((time.perf_counter() - started) * 1000)
            self.emit("tool_result", {"name": name, "elapsed_ms": elapsed, "ok": True})
            return payload
        except ToolFailure:
            self.emit(
                "tool_result", {"name": name, "elapsed_ms": round((time.perf_counter() - started) * 1000), "ok": False}
            )
            raise


class GenieAgent:
    def __init__(self, settings: Settings, *, token: str, profile: dict[str, Any], checkpoint: dict[str, Any], emit):
        self.settings = settings
        self.profile = profile
        self.token = token
        self.emit = emit
        if settings.genie_provider == "deterministic":
            if settings.app_env == "production":
                raise ProviderConfigurationError("Deterministic provider is disabled in production.")
            self.provider: Any = DeterministicProvider()
        elif settings.genie_provider == "openai_compatible":
            self.provider = OpenAICompatibleProvider(settings)
        else:
            raise ProviderConfigurationError("GENIE_PROVIDER is not supported.")
        self.checkpoint = checkpoint

    async def run(
        self, *, thread_id: str, turn_sequence: int, text: str, request_id: str, history: list[dict[str, str]]
    ) -> AgentState:
        state: AgentState = {
            "user_id": str(self.profile["user_id"]),
            "thread_id": thread_id,
            "turn_sequence": turn_sequence,
            "request_id": request_id,
            "text": text,
            "history": history,
            "profile": self.profile,
            "checkpoint": dict(self.checkpoint),
            "events": [],
            "pending_confirmation": self.checkpoint.get("pending_confirmation"),
            "tool_calls": 0,
            "model_calls": 0,
            "provider": self.provider.name,
            "model": self.provider.model,
        }

        async def extract(current: AgentState) -> AgentState:
            current["model_calls"] = 1
            current["intent"] = await self.provider.extract(current["text"], current)
            return current

        async def act(current: AgentState) -> AgentState:
            events = current["events"]
            operation = current["intent"].get("operation", "clarify")
            if operation == "clarify" or (
                current["intent"].get("query") is None
                and not current["pending_confirmation"]
                and operation == "order"
                and len(current["text"].split()) <= 3
            ):
                current["result_text"] = (
                    "What would you like to eat? Tell me a cuisine or dish, and I’ll find an eligible option."
                )
                events.append({"kind": "assistant_text_delta", "data": {"text": current["result_text"]}})
                return current
            if operation == "decline" and current.get("pending_confirmation"):
                current["result_text"] = "I left your cart unchanged and revoked that preview."
                current["pending_confirmation"] = None
                events.append({"kind": "assistant_text_delta", "data": {"text": current["result_text"]}})
                return current
            async with httpx.AsyncClient(headers={"Authorization": f"Bearer {self.token}"}) as http_client:
                async with streamable_http_client(self.settings.genie_mcp_url, http_client=http_client) as (
                    read,
                    write,
                    _,
                ):
                    async with ClientSession(read, write) as session:
                        await session.initialize()

                        def record_tool_event(kind: str, data: dict[str, Any]) -> None:
                            if kind == "tool_call_start":
                                current["tool_calls"] = current.get("tool_calls", 0) + 1
                            events.append({"kind": kind, "data": data})

                        client = MCPToolClient(
                            self.settings.genie_mcp_url,
                            self.token,
                            emit=record_tool_event,
                        )
                        if operation == "place" and current.get("pending_confirmation"):
                            try:
                                order = await client.call(
                                    session,
                                    "place_order",
                                    {
                                        "confirmation_id": current["pending_confirmation"],
                                        "request_id": current["request_id"],
                                    },
                                )
                                current["last_order_id"] = str(order.get("order_id"))
                                current["pending_confirmation"] = None
                                current["result_text"] = "Your order is placed. I’ll keep its status here."
                                events.append({"kind": "order_status", "data": {"order": _safe_order(order)}})
                                events.append(
                                    {"kind": "assistant_text_delta", "data": {"text": current["result_text"]}}
                                )
                                return current
                            except ToolFailure as exc:
                                if exc.code in {"FORBIDDEN", "APPROVAL_REQUIRED"}:
                                    stage = "high" if "second" in exc.message.lower() else "normal"
                                    kind = "high_value_approval_required" if stage == "high" else "approval_required"
                                    events.append({"kind": kind, "data": {"stage": stage}})
                                    current["result_text"] = (
                                        "Please approve this checkout in the browser before I place it."
                                    )
                                    events.append(
                                        {"kind": "assistant_text_delta", "data": {"text": current["result_text"]}}
                                    )
                                    return current
                                raise
                        if operation == "track":
                            order_id = current.get("checkpoint", {}).get("last_order_id")
                            if not order_id:
                                current["result_text"] = "I don’t have an unambiguous recent order in this conversation yet."
                                events.append({"kind": "assistant_text_delta", "data": {"text": current["result_text"]}})
                                return current
                            result = await client.call(session, "track_order", {"order_id": order_id})
                            current["result_text"] = f"Your latest order is {result.get('status', 'being prepared')}."
                            events.append({"kind": "order_status", "data": {"order": _safe_order(result)}})
                            events.append({"kind": "assistant_text_delta", "data": {"text": current["result_text"]}})
                            return current
                        if operation == "cancel":
                            order_id = current.get("checkpoint", {}).get("last_order_id")
                            if order_id:
                                result = await client.call(session, "cancel_order", {"order_id": order_id})
                                current["result_text"] = f"Your order is now {result.get('status', 'cancelled')}."
                                events.append({"kind": "order_status", "data": {"order": _safe_order(result)}})
                            else:
                                current["result_text"] = "Tell me which order to cancel if you have more than one."
                            events.append({"kind": "assistant_text_delta", "data": {"text": current["result_text"]}})
                            return current
                        intent = current["intent"]
                        constraints = {
                            "diet": intent.get("diet") or self.profile.get("diet"),
                            "exclude_allergens": sorted(
                                set(self.profile.get("allergens", []) + intent.get("allergens", []))
                            ),
                        }
                        if intent.get("budget") is not None:
                            constraints["max_total"] = intent["budget"]
                        if intent.get("spicy"):
                            constraints["min_spice"] = 4
                        if intent.get("less_spicy"):
                            cart = await client.call(session, "view_cart", {})
                            items = cart.get("items", [])
                            if not items:
                                current["result_text"] = "There is no dish in the cart to swap yet."
                                events.append(
                                    {"kind": "assistant_text_delta", "data": {"text": current["result_text"]}}
                                )
                                return current
                            source = items[-1]
                            search = await client.call(
                                session,
                                "search_dishes",
                                {
                                    "quantity": source["quantity"],
                                    "replacing_dish_id": source["dish_id"],
                                    "filters": {
                                        "constraints": {**constraints, "max_spice": max(0, source["spice_level"] - 1)}
                                    },
                                },
                            )
                        elif intent.get("usual") and self.profile.get("usual"):
                            usual = self.profile["usual"]
                            menu = await client.call(
                                session,
                                "get_menu",
                                {"restaurant_id": usual["restaurant_id"], "limit": 100},
                            )
                            usual_dish = next(
                                (item for item in menu.get("items", []) if item.get("id") == usual["dish_id"]),
                                None,
                            )
                            if usual_dish is None:
                                current["result_text"] = (
                                    "Your usual dish is no longer on that menu, so I did not substitute it silently."
                                )
                                events.append(
                                    {"kind": "assistant_text_delta", "data": {"text": current["result_text"]}}
                                )
                                return current
                            cart_state = await client.call(session, "view_cart", {})
                            search = {"items": [{"dish": usual_dish}], "cart_version": cart_state.get("version")}
                        else:
                            search = await client.call(
                                session,
                                "search_dishes",
                                {
                                    "quantity": intent.get("quantity") or 1,
                                    "filters": {
                                        "query": intent.get("query"),
                                        "cuisine": intent.get("cuisine"),
                                        "constraints": constraints,
                                    },
                                },
                            )
                        candidates = search.get("items", []) if isinstance(search, dict) else []
                        if not candidates:
                            current["result_text"] = (
                                "I couldn’t find an option that satisfies all of your diet, allergen, budget and delivery constraints."
                            )
                            events.append({"kind": "assistant_text_delta", "data": {"text": current["result_text"]}})
                            return current
                        chosen = candidates[0].get("dish", candidates[0])
                        cart = await client.call(
                            session,
                            "add_to_cart",
                            {
                                "dish_id": chosen["id"],
                                "quantity": intent.get("quantity") or 1,
                                "operation": "replace" if intent.get("less_spicy") else "add",
                                "replacement_dish_id": (items[-1]["dish_id"] if intent.get("less_spicy") else None),
                                "expected_version": search.get("cart_version"),
                                "request_id": f"{current['thread_id']}:{current['turn_sequence']}:cart",
                                "constraints": constraints,
                            },
                        )
                        events.append({"kind": "cart_update", "data": _safe_cart(cart)})
                        preview = await client.call(session, "preview_order", {"expected_version": cart.get("version")})
                        confirmation = preview.get("confirmation_id")
                        current["pending_confirmation"] = confirmation
                        current["result_text"] = (
                            f"I found {chosen['name']} and prepared a checkout preview. Review it in the cart panel, then approve it there."
                        )
                        events.append({"kind": "preview_ready", "data": _safe_preview(preview)})
                        events.append({"kind": "approval_required", "data": {"stage": "normal"}})
                        events.append({"kind": "assistant_text_delta", "data": {"text": current["result_text"]}})
            return current

        async def finalize(current: AgentState) -> AgentState:
            current["checkpoint"] = {
                "pending_confirmation": current.get("pending_confirmation"),
                "last_intent": current.get("intent", {}),
                "last_dish_id": _last_dish_id(current.get("events", [])),
                "phase": "awaiting_yes" if current.get("pending_confirmation") else "discovering",
                "last_order_id": current.get("last_order_id") or current.get("checkpoint", {}).get("last_order_id"),
                "provider": current.get("provider"),
                "model": current.get("model"),
            }
            current["latency_ms"] = current.get("latency_ms", 0)
            current["events"].append(
                {
                    "kind": "turn_complete",
                    "data": {"tool_calls": current.get("tool_calls", 0), "model_calls": current.get("model_calls", 0)},
                }
            )
            return current

        graph = StateGraph(AgentState)
        graph.add_node("extract", extract)  # type: ignore[call-overload]
        graph.add_node("act", act)  # type: ignore[call-overload]
        graph.add_node("finalize", finalize)  # type: ignore[call-overload]
        graph.add_edge(START, "extract")
        graph.add_edge("extract", "act")
        graph.add_edge("act", "finalize")
        graph.add_edge("finalize", END)
        started = time.perf_counter()
        result = cast(AgentState, await graph.compile().ainvoke(state))
        result["latency_ms"] = round((time.perf_counter() - started) * 1000)
        return result


def _last_dish_id(events: list[dict[str, Any]]) -> str | None:
    for event in reversed(events):
        data = event.get("data", {})
        for key in ("items",):
            if data.get(key):
                return data[key][-1].get("dish_id")
    return None


def _safe_cart(cart: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in cart.items() if key not in {"address", "address_text"}}


def _safe_preview(preview: dict[str, Any]) -> dict[str, Any]:
    cart = _safe_cart(preview.get("cart", {}))
    return {
        "cart": cart,
        "address_label": preview.get("address_label"),
        "expires_at": preview.get("expires_at"),
        "requires_extra_confirmation": preview.get("requires_extra_confirmation", False),
    }


def _safe_order(order: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in order.items() if key not in {"address_snapshot", "address_text"}}
