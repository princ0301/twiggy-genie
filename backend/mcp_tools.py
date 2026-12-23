"""The authenticated MCP commerce adapter.

This module is deliberately a thin protocol adapter.  All catalogue, cart,
confirmation and order policy remains in :mod:`backend.commerce`; MCP never
receives a database handle and never executes SQL itself.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import math
import uuid
from base64 import b64decode, urlsafe_b64encode
from collections.abc import Callable
from contextlib import contextmanager
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field, RootModel, StrictFloat, StrictInt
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

LOGGER = logging.getLogger("twiggy")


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
    pass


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
    proposal: ConstraintProposal


class ActionApplied(MCPModel):
    state: Literal["applied"] = "applied"
    cart: CartView


class ConstraintRevisionPatch(MCPModel):
    max_total: StrictInt | None = Field(default=None, ge=0)
    min_spice: StrictInt | None = Field(default=None, ge=0, le=5)
    max_spice: StrictInt | None = Field(default=None, ge=0, le=5)
    max_eta_minutes: StrictInt | None = Field(default=None, ge=1)


ConstraintProposal = ConstraintRevisionPatch


class BudgetProposal(MCPModel):
    new_default_limit: StrictInt = Field(ge=0)


class BudgetChallenge(MCPModel):
    state: Literal["challenge"] = "challenge"
    purpose: Literal["default_override"] = "default_override"
    ack: str
    expires_at: str
    cart_version: int
    proposal: BudgetProposal


class BudgetActionResult(RootModel[BudgetChallenge | ActionApplied]):
    pass


class ConstraintActionResult(RootModel[ActionChallenge | ActionApplied]):
    pass


MCPLimit = Annotated[StrictInt, Field(ge=1, le=100)]
MCPQuantity = Annotated[StrictInt, Field(ge=1, le=99)]
MCPVersion = Annotated[StrictInt, Field(ge=1)]
MCPBudget = Annotated[StrictInt, Field(ge=0)]
MCPPrice = Annotated[StrictInt, Field(ge=0)]
MCPRating = Annotated[StrictFloat, Field(ge=0, le=5)]
MCPOffset = Annotated[StrictInt, Field(ge=0)]


_Factory = sessionmaker
_session_factory: _Factory | None = None
_cursor_signing_key: bytes | None = None
_CURSOR_PREFIX = "v1"
_CURSOR_MAX_BYTES = 2048
_CURSOR_DOMAIN = b"twiggy-genie:mcp:search-dishes:v1"


def configure(session_factory: _Factory, cursor_signing_key: str) -> None:
    global _session_factory, _cursor_signing_key
    _session_factory = session_factory
    if not cursor_signing_key or len(cursor_signing_key) < 32:
        raise ValueError("MCP cursor signing key must contain at least 32 characters")
    _cursor_signing_key = cursor_signing_key.encode("utf-8")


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


def _approved_error_body(value: str) -> str | None:
    """Return only validated domain JSON; never expose arbitrary SDK text."""
    try:
        payload = json.loads(value)
        error = payload["error"]
        if (
            isinstance(payload, dict)
            and set(payload) == {"error"}
            and isinstance(error, dict)
            and set(error) == {"code", "message", "details"}
            and isinstance(error["code"], str)
            and isinstance(error["message"], str)
            and isinstance(error["details"], dict)
        ):
            return value
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        pass
    return None


def _run[T](fn: Callable[[Session], T]) -> T:
    try:
        with _db() as db:
            return fn(db)
    except DomainError as exc:
        raise _tool_error(exc.code, exc.message, exc.details) from exc
    except Exception as exc:
        # Never turn driver/SQL/configuration details into model-visible text.
        raise _tool_error("INTERNAL_ERROR", "The request could not be completed.") from exc


def execute_place_order(
    principal: Principal,
    confirmation_id: str,
    *,
    high_value_ack: str | None = None,
    request_id: str | None = None,
    raise_domain_errors: bool = False,
) -> OrderView:
    """Execute placement through the same adapter used by the MCP tool.

    Browser approval uses this adapter rather than calling the commerce service
    on a second, divergent path.  The policy and transaction remain in the
    shared commerce layer, while the MCP adapter owns the authenticated
    operation boundary.
    """

    try:
        with _db() as db:
            result = place_order(
                db,
                principal,
                confirmation_id,
                high_value_ack=high_value_ack,
                request_id=request_id,
            )
    except DomainError as exc:
        if raise_domain_errors:
            raise
        raise _tool_error(exc.code, exc.message, exc.details) from exc
    except Exception as exc:
        LOGGER.warning("mcp_place_order_internal type=%s", type(exc).__name__)
        if raise_domain_errors:
            raise
        raise _tool_error("INTERNAL_ERROR", "The request could not be completed.") from exc
    return OrderView.model_validate(result)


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


def _cursor(
    payload: dict[str, Any], principal: Principal, *, query: str, quantity: int, replacement: str | None
) -> str | None:
    sort_key = payload.get("next_sort_key")
    if sort_key is None:
        return None
    if _cursor_signing_key is None:
        raise _tool_error("SERVICE_UNAVAILABLE", "Cursor signing is not configured.")
    body = json.dumps(
        {
            "u": str(principal.user_id),
            "q": query,
            "n": quantity,
            "r": replacement,
            "v": payload["cart_version"],
            "p": payload["profile_version"],
            "c": payload["catalogue_revision"],
            "d": payload["address_revision"],
            "a": sort_key,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    signing_key = hmac.new(_cursor_signing_key, _CURSOR_DOMAIN, hashlib.sha256).digest()
    signature = hmac.new(signing_key, body, hashlib.sha256).digest()
    token = ".".join(
        (_CURSOR_PREFIX, urlsafe_b64encode(body).decode("ascii"), urlsafe_b64encode(signature).decode("ascii"))
    )
    if len(token.encode("ascii")) > _CURSOR_MAX_BYTES:
        raise _tool_error("SERVICE_UNAVAILABLE", "Cursor could not be issued.")
    return token


def _decode_cursor(
    cursor: str | None,
    principal: Principal,
    *,
    query: str,
    quantity: int,
    replacement: str | None,
    cart_version: int | None,
) -> dict[str, Any] | None:
    if not cursor:
        return None
    try:
        if len(cursor.encode("ascii")) > _CURSOR_MAX_BYTES:
            raise ValueError
        prefix, encoded_body, encoded_signature = cursor.split(".")
        if prefix != _CURSOR_PREFIX or not encoded_body or not encoded_signature:
            raise ValueError
        body = b64decode(encoded_body.encode("ascii"), altchars=b"-_", validate=True)
        signature = b64decode(encoded_signature.encode("ascii"), altchars=b"-_", validate=True)
        if _cursor_signing_key is None:
            raise ValueError
        signing_key = hmac.new(_cursor_signing_key, _CURSOR_DOMAIN, hashlib.sha256).digest()
        expected = hmac.new(signing_key, body, hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        value = json.loads(body)
        if not isinstance(value, dict) or set(value) != {"u", "q", "n", "r", "v", "p", "c", "d", "a"}:
            raise ValueError
        sort_key = value["a"]
        if (
            not isinstance(value["u"], str)
            or value["u"] != str(principal.user_id)
            or value["q"] != query
            or not isinstance(value["q"], str)
            or not isinstance(value["n"], int)
            or isinstance(value["n"], bool)
            or value["n"] != quantity
            or value["r"] != replacement
            or not isinstance(value["v"], int)
            or isinstance(value["v"], bool)
            or (cart_version is not None and value["v"] != cart_version)
            or not isinstance(value["p"], int)
            or isinstance(value["p"], bool)
            or value["p"] < 1
            or not isinstance(value["c"], str)
            or len(value["c"]) != 64
            or not all(character in "0123456789abcdef" for character in value["c"])
            or not isinstance(value["d"], str)
            or len(value["d"]) > 128
            or not isinstance(sort_key, list)
            or len(sort_key) != 5
            or not isinstance(sort_key[0], int)
            or isinstance(sort_key[0], bool)
            or not isinstance(sort_key[1], (int, float))
            or isinstance(sort_key[1], bool)
            or not math.isfinite(float(sort_key[1]))
            or not isinstance(sort_key[2], int)
            or isinstance(sort_key[2], bool)
            or not isinstance(sort_key[3], int)
            or isinstance(sort_key[3], bool)
            or not isinstance(sort_key[4], str)
        ):
            raise ValueError
        return value
    except (ValueError, KeyError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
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
            candidate = message[len(marker) :] if message.startswith(marker) else message
            approved = _approved_error_body(candidate)
            if approved is not None:
                raise ToolError(approved) from exc
            # Argument validation is a protocol/schema failure and remains
            # distinguishable to clients. Output conversion failures and all
            # other exceptions are sanitized to the generic internal envelope.
            if not convert_result and "validation error for" in candidate:
                raise
            raise _tool_error("INTERNAL_ERROR", "The request could not be completed.") from exc

    object.__setattr__(tool, "run", run_without_business_prefix)


def register_tools(mcp: FastMCP, session_factory: _Factory, cursor_signing_key: str) -> None:
    """Register all P4 tools once and configure their shared service factory."""
    configure(session_factory, cursor_signing_key)
    if mcp._tool_manager.list_tools():
        return

    def search_restaurants_tool(
        ctx: Context,
        city: str | None = None,
        cuisine: str | None = None,
        query: str | None = None,
        min_rating: MCPRating | None = None,
        max_price: MCPPrice | None = None,
        open_only: bool = True,
        limit: MCPLimit = 25,
        offset: MCPOffset = 0,
        constraints: Constraints | None = None,
    ) -> RestaurantPage:
        principal = _principal(ctx)
        request = RestaurantFilters(
            city=city,
            cuisine=cuisine,
            query=query,
            min_rating=min_rating,
            max_price=max_price,
            open_only=open_only,
            limit=limit,
            offset=offset,
            constraints=constraints,
        )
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
        quantity: MCPQuantity | None = None,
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
        result = _run(
            lambda db: mutate_cart(
                db,
                principal.user_id,
                payload,
                principal=principal,
            )
        )
        return CartView.model_validate(result)

    def view_cart_tool(ctx: Context) -> CartView:
        principal = _principal(ctx)
        return CartView.model_validate(_run(lambda db: view_cart(db, principal.user_id)))

    def preview_order_tool(
        ctx: Context,
        expected_version: MCPVersion | None = None,
        constraints: Constraints | None = None,
    ) -> PreviewView:
        principal = _principal(ctx)
        result = _run(
            lambda db: preview_order(
                db,
                principal,
                constraints,
                expected_version,
            )
        )
        return PreviewView.model_validate(result)

    def place_order_tool(
        ctx: Context,
        confirmation_id: str,
        high_value_ack: str | None = None,
        request_id: str | None = None,
    ) -> OrderView:
        principal = _principal(ctx)
        return execute_place_order(
            principal,
            confirmation_id,
            high_value_ack=high_value_ack,
            request_id=request_id,
        )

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
        cursor: str | None = None,
    ) -> DishSearchPage:
        principal = _principal(ctx)
        filters_value = filters or DishSearchFilters()
        service_filters = _filter(filters_value, open_only=True)
        q = filters_value.model_dump(exclude={"cursor"}, exclude_none=True) | {
            "quantity": quantity,
            "replacing_dish_id": replacing_dish_id,
        }
        cursor_state = _decode_cursor(
            cursor,
            principal,
            query=json.dumps(q, sort_keys=True, default=str),
            quantity=quantity,
            replacement=replacing_dish_id,
            cart_version=None,
        )
        after_sort_key = tuple(cursor_state["a"]) if cursor_state is not None else None
        result = _run(
            lambda db: search_dishes(
                db,
                principal.user_id,
                quantity,
                service_filters,
                replacing_dish_id,
                after_sort_key=after_sort_key,
                expected_cart_version=None if cursor_state is None else cursor_state["v"],
                expected_profile_version=None if cursor_state is None else cursor_state["p"],
                expected_catalogue_revision=None if cursor_state is None else cursor_state["c"],
                expected_address_revision=None if cursor_state is None else cursor_state["d"],
            )
        )
        return DishSearchPage(
            items=[DishSearchItem.model_validate(item) for item in result["items"]],
            cart_version=result["cart_version"],
            next_cursor=_cursor(
                result,
                principal,
                query=json.dumps(q, sort_keys=True, default=str),
                quantity=quantity,
                replacement=replacing_dish_id,
            ),
        )

    def update_cart_budget_tool(
        ctx: Context,
        expected_version: MCPVersion,
        new_default_limit: MCPBudget,
        ack: str | None = None,
    ) -> BudgetActionResult:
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
            return BudgetActionResult(
                BudgetChallenge(
                    ack=result["action_nonce"],
                    expires_at=result["expires_at"],
                    cart_version=result["cart_version"],
                    proposal=BudgetProposal(new_default_limit=new_default_limit),
                )
            )
        result = _run(
            lambda db: apply_budget_override(
                db,
                principal,
                expected_version,
                new_default_limit,
                ack,
            )
        )
        return BudgetActionResult(ActionApplied(cart=CartView.model_validate(result)))

    def revise_cart_constraints_tool(
        ctx: Context,
        expected_version: MCPVersion,
        patch: ConstraintRevisionPatch,
        ack: str | None = None,
    ) -> ConstraintActionResult:
        principal = _principal(ctx)
        if not patch.model_fields_set:
            raise _tool_error("INVALID_INPUT", "Constraint revision must change at least one bound.")
        full_patch = Constraints(**patch.model_dump(exclude_unset=True))
        if ack is None:
            result = _run(
                lambda db: create_constraint_challenge(
                    db,
                    principal,
                    expected_version,
                    full_patch,
                )
            )
            return ConstraintActionResult(
                ActionChallenge(
                    ack=result["action_nonce"],
                    expires_at=result["expires_at"],
                    cart_version=result["cart_version"],
                    proposal=ConstraintProposal(**full_patch.model_dump(exclude_unset=True)),
                    purpose="constraint_revision",
                )
            )
        result = _run(
            lambda db: apply_constraint_revision(
                db,
                principal,
                expected_version,
                full_patch,
                ack,
            )
        )
        return ConstraintActionResult(ActionApplied(cart=CartView.model_validate(result)))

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
