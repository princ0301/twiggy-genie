"""The authenticated MCP commerce adapter.

This module is deliberately a thin protocol adapter.  All catalogue, cart,
confirmation and order policy remains in :mod:`backend.commerce`; MCP never
receives a database handle and never executes SQL itself.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import uuid
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Callable
from contextlib import contextmanager
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt
from sqlalchemy.orm import Session, sessionmaker

from backend.auth import Principal
from backend.commerce import (
    apply_budget_override,
    apply_constraint_revision,
    cancel_order,
    create_constraint_challenge,
    get_menu,
    mutate_cart,
    place_order,
    preview_order,
    search_dishes,
    search_restaurants,
    track_order,
    view_cart,
)
from backend.schemas import (
    CartItemInput,
    CartView,
    Constraints,
    DishView,
    Filters,
    OrderView,
    PreviewView,
    RestaurantView,
)
from backend.service import DomainError


class MCPModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _FilterFields(MCPModel):
    city: str | None = None
    cuisine: str | None = None
    query: str | None = None
    min_rating: StrictFloat | None = Field(default=None, ge=0, le=5)
    max_price: StrictInt | None = Field(default=None, ge=0)
    limit: StrictInt = Field(default=25, ge=1, le=100)
    constraints: Constraints | None = None


class RestaurantFilters(_FilterFields):
    open_only: bool = True
    offset: StrictInt = Field(default=0, ge=0)


class DishSearchFilters(_FilterFields):
    cursor: str | None = None


class RestaurantPage(MCPModel):
    items: list[RestaurantView]
    next_offset: int | None = None


class DishPage(MCPModel):
    items: list[DishView]
    next_offset: int | None = None


class DishSearchItem(MCPModel):
    dish: DishView
    projected_total: int
    projected_eta_minutes: int | None


class DishSearchPage(MCPModel):
    items: list[DishSearchItem]
    next_cursor: str | None = None
    cart_version: int


class TrackRequest(MCPModel):
    order_id: uuid.UUID | None = None
    confirmation_id: str | None = None


class ActionChallenge(MCPModel):
    state: Literal["challenge"] = "challenge"
    purpose: Literal["constraint_revision", "default_override"]
    ack: str
    expires_at: str
    cart_version: int
    proposal: dict[str, Any] = Field(default_factory=dict)


class ActionApplied(MCPModel):
    state: Literal["applied"] = "applied"
    cart: CartView


class ConstraintRevisionPatch(MCPModel):
    max_total: StrictInt | None = Field(default=None, ge=0)
    min_spice: StrictInt | None = Field(default=None, ge=0, le=5)
    max_spice: StrictInt | None = Field(default=None, ge=0, le=5)
    max_eta_minutes: StrictInt | None = Field(default=None, ge=1)


class BudgetChallenge(MCPModel):
    state: Literal["challenge"] = "challenge"
    purpose: Literal["default_override"] = "default_override"
    ack: str
    expires_at: str
    cart_version: int
    proposal: dict[str, int]


MCPLimit = Annotated[StrictInt, Field(ge=1, le=100)]
MCPQuantity = Annotated[StrictInt, Field(ge=1, le=99)]
MCPVersion = Annotated[StrictInt, Field(ge=1)]
MCPBudget = Annotated[StrictInt, Field(ge=0)]
MCPPrice = Annotated[StrictInt, Field(ge=0)]
MCPRating = Annotated[StrictFloat, Field(ge=0, le=5)]
MCPOffset = Annotated[StrictInt, Field(ge=0)]


_Factory = sessionmaker
_session_factory: _Factory | None = None


def configure(session_factory: _Factory) -> None:
    global _session_factory
    _session_factory = session_factory


def _principal(ctx: Context) -> Principal:
    request = ctx.request_context.request
    if request is None:
        raise _tool_error("UNAUTHENTICATED", "Authentication required.")
    principal = request.scope.get("twiggy.principal")
    if not isinstance(principal, Principal):
        raise _tool_error("UNAUTHENTICATED", "Authentication required.")
    return principal


@contextmanager
def _db() -> Any:
    if _session_factory is None:
        raise _tool_error("SERVICE_UNAVAILABLE", "MCP service is not configured.", {})
    db = _session_factory()
    try:
        yield db
    finally:
        db.close()


def _tool_error(code: str, message: str, details: dict[str, Any] | None = None) -> ToolError:
    return ToolError(json.dumps({"error": {"code": code, "message": message, "details": details or {}}}))


def _run[T](fn: Callable[[Session], T]) -> T:
    try:
        with _db() as db:
            return fn(db)
    except DomainError as exc:
        raise _tool_error(exc.code, exc.message, exc.details) from exc


def _filter(value: _FilterFields | None, *, open_only: bool, offset: int = 0) -> Filters:
    value = value or _FilterFields()
    constraints = value.constraints.model_dump(exclude_none=True) if value.constraints else {}
    filters = Filters(
        city=value.city,
        cuisine=value.cuisine,
        query=value.query,
        min_rating=value.min_rating,
        max_price=value.max_price,
        open_only=open_only,
        limit=value.limit,
        offset=offset,
        **constraints,
    )
    return filters


def _cursor(payload: dict[str, Any], principal: Principal, *, query: str) -> str | None:
    offset = payload.get("next_offset")
    if offset is None:
        return None
    body = json.dumps(
        {"u": str(principal.user_id), "o": offset, "q": query, "v": payload.get("cart_version")}, sort_keys=True
    ).encode()
    key = os.getenv("JWT_SIGNING_KEY", "development-only-change-me").encode()
    sig = hmac.new(key, body, hashlib.sha256).digest()[:16]
    return urlsafe_b64encode(body + b"." + sig).decode()


def _offset(cursor: str | None, principal: Principal, *, query: str, cart_version: int | None = None) -> int:
    if not cursor:
        return 0
    try:
        raw = urlsafe_b64decode(cursor.encode())
        body, sig = raw.rsplit(b".", 1)
        key = os.getenv("JWT_SIGNING_KEY", "development-only-change-me").encode()
        if not hmac.compare_digest(sig, hmac.new(key, body, hashlib.sha256).digest()[:16]):
            raise ValueError
        value = json.loads(body)
        if value.get("u") != str(principal.user_id) or value.get("q") != query:
            raise ValueError
        if cart_version is not None and value.get("v") != cart_version:
            raise ValueError
        return int(value["o"])
    except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise _tool_error("INVALID_CURSOR", "The pagination cursor is invalid.") from exc


def _register(mcp: FastMCP, *, name: str, description: str, fn: Any) -> None:
    mcp.tool(name=name, description=description, structured_output=True)(fn)
    # FastMCP's generated argument models are permissive by default.  MCP
    # clients must not be able to smuggle undocumented fields into a tool.
    tool = mcp._tool_manager.get_tool(name)
    assert tool is not None
    tool.fn_metadata.arg_model.model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)
    tool.fn_metadata.arg_model.model_rebuild(force=True)
    tool.parameters = tool.fn_metadata.arg_model.model_json_schema()
    # The SDK currently prefixes every ToolError with ``Error executing
    # tool ...``.  Strip only that transport prefix so business failures stay
    # the documented machine-readable JSON envelope.
    original_run = tool.run

    async def run_without_business_prefix(
        arguments: dict[str, Any], context: Context | None = None, convert_result: bool = False
    ) -> Any:
        try:
            return await original_run(arguments, context=context, convert_result=convert_result)
        except ToolError as exc:
            marker = f"Error executing tool {name}: "
            message = str(exc)
            if message.startswith(marker):
                raise ToolError(message[len(marker) :]) from exc
            raise

    object.__setattr__(tool, "run", run_without_business_prefix)


def register_tools(mcp: FastMCP, session_factory: _Factory) -> None:
    """Register all P4 tools once and configure their shared service factory."""
    configure(session_factory)
    if mcp._tool_manager.list_tools():
        return

    def search_restaurants_tool(ctx: Context, filters: RestaurantFilters | None = None) -> RestaurantPage:
        principal = _principal(ctx)
        request = filters or RestaurantFilters()
        service_filters = _filter(request, open_only=request.open_only, offset=request.offset)
        result = _run(lambda db: search_restaurants(db, principal.user_id, service_filters))
        return RestaurantPage(
            items=[RestaurantView.model_validate(item) for item in result["items"]],
            next_offset=result["next_offset"],
        )

    def get_menu_tool(
        ctx: Context,
        restaurant_id: str,
        query: str | None = None,
        min_rating: MCPRating | None = None,
        max_price: MCPPrice | None = None,
        limit: MCPLimit = 25,
        offset: MCPOffset = 0,
        constraints: Constraints | None = None,
    ) -> DishPage:
        principal = _principal(ctx)
        request = _FilterFields(
            query=query,
            min_rating=min_rating,
            max_price=max_price,
            limit=limit,
            constraints=constraints,
        )
        service_filters = _filter(request, open_only=False, offset=offset)
        result = _run(lambda db: get_menu(db, principal.user_id, restaurant_id, service_filters))
        return DishPage(
            items=[DishView.model_validate(item) for item in result["items"]],
            next_offset=result["next_offset"],
        )

    def add_to_cart_tool(
        ctx: Context,
        dish_id: str,
        quantity: MCPQuantity = 1,
        operation: Literal["add", "set", "remove", "replace"] = "add",
        replacement_dish_id: str | None = None,
        expected_version: MCPVersion | None = None,
        request_id: str | None = None,
        constraints: Constraints | None = None,
    ) -> CartView:
        principal = _principal(ctx)
        payload = CartItemInput(
            dish_id=dish_id,
            quantity=quantity,
            operation=operation,
            replacement_dish_id=replacement_dish_id,
            expected_version=expected_version,
            request_id=request_id,
            constraints=constraints,
        )
        result = _run(lambda db: mutate_cart(db, principal.user_id, payload))
        return CartView.model_validate(result)

    def view_cart_tool(ctx: Context) -> CartView:
        principal = _principal(ctx)
        return CartView.model_validate(_run(lambda db: view_cart(db, principal.user_id)))

    def preview_order_tool(
        ctx: Context, expected_version: MCPVersion | None = None, constraints: Constraints | None = None
    ) -> PreviewView:
        principal = _principal(ctx)
        result = _run(lambda db: preview_order(db, principal, constraints, expected_version))
        return PreviewView.model_validate(result)

    def place_order_tool(
        ctx: Context, confirmation_id: str, high_value_ack: str | None = None, request_id: str | None = None
    ) -> OrderView:
        principal = _principal(ctx)
        result = _run(
            lambda db: place_order(db, principal, confirmation_id, high_value_ack=high_value_ack, request_id=request_id)
        )
        return OrderView.model_validate(result)

    def track_order_tool(
        ctx: Context, order_id: uuid.UUID | None = None, confirmation_id: str | None = None
    ) -> OrderView:
        principal = _principal(ctx)
        if (order_id is None) == (confirmation_id is None):
            raise _tool_error("INVALID_INPUT", "Provide exactly one of order_id or confirmation_id.")
        result = _run(
            lambda db: track_order(db, principal.user_id, order_id=order_id, confirmation_token=confirmation_id)
        )
        return OrderView.model_validate(result)

    def cancel_order_tool(ctx: Context, order_id: uuid.UUID) -> OrderView:
        principal = _principal(ctx)
        return OrderView.model_validate(_run(lambda db: cancel_order(db, principal.user_id, order_id)))

    def search_dishes_tool(
        ctx: Context,
        quantity: MCPQuantity = 1,
        filters: DishSearchFilters | None = None,
        replacing_dish_id: str | None = None,
    ) -> DishSearchPage:
        principal = _principal(ctx)
        filters_value = filters or DishSearchFilters()
        cursor = filters_value.cursor
        service_filters = _filter(filters_value, open_only=True)
        q = filters_value.model_dump(exclude={"cursor"}, exclude_none=True) | {
            "quantity": quantity,
            "replacing_dish_id": replacing_dish_id,
        }
        current_cart = _run(lambda db: view_cart(db, principal.user_id))
        service_filters.offset = _offset(
            cursor,
            principal,
            query=json.dumps(q, sort_keys=True, default=str),
            cart_version=current_cart["version"],
        )
        result = _run(lambda db: search_dishes(db, principal.user_id, quantity, service_filters, replacing_dish_id))
        return DishSearchPage(
            items=[DishSearchItem.model_validate(item) for item in result["items"]],
            cart_version=result["cart_version"],
            next_cursor=_cursor(result, principal, query=json.dumps(q, sort_keys=True, default=str)),
        )

    def update_cart_budget_tool(
        ctx: Context, expected_version: MCPVersion, new_default_limit: MCPBudget, ack: str | None = None
    ) -> BudgetChallenge | ActionApplied:
        principal = _principal(ctx)
        if ack is None:
            result = _run(
                lambda db: create_constraint_challenge(
                    db,
                    principal,
                    expected_version,
                    Constraints(max_total=new_default_limit),
                    purpose="default_override",
                )
            )
            cart = _run(lambda db: view_cart(db, principal.user_id))
            return BudgetChallenge(
                ack=result["action_nonce"],
                expires_at=result["expires_at"],
                cart_version=cart["version"],
                proposal={"new_default_limit": new_default_limit},
            )
        result = _run(lambda db: apply_budget_override(db, principal, expected_version, new_default_limit, ack))
        return ActionApplied(cart=CartView.model_validate(result))

    def revise_cart_constraints_tool(
        ctx: Context, expected_version: MCPVersion, patch: ConstraintRevisionPatch, ack: str | None = None
    ) -> ActionChallenge | ActionApplied:
        principal = _principal(ctx)
        if not patch.model_fields_set:
            raise _tool_error("INVALID_INPUT", "Constraint revision must change at least one bound.")
        full_patch = Constraints(**patch.model_dump(exclude_unset=True))
        if ack is None:
            result = _run(lambda db: create_constraint_challenge(db, principal, expected_version, full_patch))
            cart = _run(lambda db: view_cart(db, principal.user_id))
            return ActionChallenge(
                ack=result["action_nonce"],
                expires_at=result["expires_at"],
                cart_version=cart["version"],
                proposal=full_patch.model_dump(exclude_unset=True),
                purpose="constraint_revision",
            )
        result = _run(lambda db: apply_constraint_revision(db, principal, expected_version, full_patch, ack))
        return ActionApplied(cart=CartView.model_validate(result))

    _register(
        mcp, name="search_restaurants", description="Search the safe restaurant catalogue.", fn=search_restaurants_tool
    )
    _register(mcp, name="get_menu", description="Browse a restaurant menu.", fn=get_menu_tool)
    _register(
        mcp, name="add_to_cart", description="Add, set, remove or replace a dish in the cart.", fn=add_to_cart_tool
    )
    _register(mcp, name="view_cart", description="View the authenticated user's cart.", fn=view_cart_tool)
    _register(
        mcp, name="preview_order", description="Create a short-lived order confirmation preview.", fn=preview_order_tool
    )
    _register(
        mcp, name="place_order", description="Place an order using an unexpired confirmation.", fn=place_order_tool
    )
    _register(mcp, name="track_order", description="Track one owned order or confirmation.", fn=track_order_tool)
    _register(
        mcp,
        name="cancel_order",
        description="Cancel one owned order when cancellation is allowed.",
        fn=cancel_order_tool,
    )
    _register(
        mcp, name="search_dishes", description="Find eligible dishes for a cart operation.", fn=search_dishes_tool
    )
    _register(
        mcp,
        name="update_cart_budget",
        description="Request or apply an authorized default budget override.",
        fn=update_cart_budget_tool,
    )
    _register(
        mcp,
        name="revise_cart_constraints",
        description="Request or apply an authorized cart constraint revision.",
        fn=revise_cart_constraints_tool,
    )
