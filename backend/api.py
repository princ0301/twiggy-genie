"""FastAPI application and REST adapters for the P2/P3 foundation."""

# The route signatures and SSE envelopes intentionally remain explicit.
# ruff: noqa: E501

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from backend.auth import Principal, enforce_cookie_csrf, get_principal, get_refresh_principal, revoke_session
from backend.commerce import (
    _open_handle,
    apply_budget_override,
    apply_constraint_revision,
    approve_confirmation,
    approve_genie_confirmation,
    cancel_order,
    create_constraint_challenge,
    decline_confirmation,
    decline_genie_confirmation,
    get_menu,
    get_order,
    issue_confirmation_action,
    issue_genie_approval_action,
    list_orders,
    mutate_cart,
    pending_actions,
    place_order,
    preview_order,
    reset_cart,
    search_dishes,
    search_restaurants,
    track_order,
    view_cart,
)
from backend.config import Settings, get_settings
from backend.db import build_engine, check_database, get_db
from backend.genie_agent import (
    ExecutionFenceError,
    GenieAgent,
    ProviderConfigurationError,
    ProviderFailure,
    ToolFailure,
    call_authenticated_mcp_tool,
)
from backend.mcp_server import build_mcp_app, create_mcp_server, mcp
from backend.models import Cart, Confirmation, Conversation, Turn
from backend.ratelimit import SlidingWindowLimiter, database_allow
from backend.schemas import (
    AddressCreate,
    AddressList,
    AddressSelectionRequest,
    AddressUpdate,
    BudgetOverrideChallengeRequest,
    BudgetOverrideRequest,
    CartItemInput,
    CartResetRequest,
    ChatTurnRequest,
    ConfirmationActionRequest,
    ConfirmationChallengeRequest,
    ConstraintChallengeRequest,
    ConstraintRevisionRequest,
    Constraints,
    Filters,
    GenieApprovalCommitRequest,
    GenieApprovalRequest,
    GenieRevisionCommitRequest,
    LoginRequest,
    MCPTokenRequest,
    PlaceOrderRequest,
    PreviewRequest,
    ProfileInput,
    ProfilePatch,
    ProfileView,
    SearchDishesRequest,
    SignupRequest,
    TokenResponse,
)
from backend.service import (
    DomainError,
    add_address,
    authenticate_member_session_tokens,
    create_eval_token,
    create_member_session_tokens,
    delete_address,
    issue_mcp_token,
    list_addresses,
    preference_context,
    profile_view,
    rotate_member_session_tokens,
    select_address,
    update_address,
    update_profile,
)

LOGGER = logging.getLogger("twiggy")

_ADDRESS_REQUIRED_GUIDANCE = (
    "Please add an active delivery address in Profile before searching dishes, then retry."
)


def _address_required_guidance(error: BaseException) -> str | None:
    """Return actionable guidance for an address validation failure.

    The MCP SDK can wrap tool failures in an ExceptionGroup while closing its
    stream. Keep the domain validation intact, but recognize this one expected
    user-actionable failure through that wrapper.
    """

    if isinstance(error, ToolFailure) and error.code == "ADDRESS_REQUIRED":
        return _ADDRESS_REQUIRED_GUIDANCE
    if isinstance(error, BaseExceptionGroup):
        for child in error.exceptions:
            guidance = _address_required_guidance(child)
            if guidance:
                return guidance
    return None


def _turn_request_digest(request_id: str, text: str) -> str:
    return hashlib.sha256(json.dumps({"request_id": request_id, "text": text}, sort_keys=True).encode()).hexdigest()


def assert_turn_execution_fence(
    factory: sessionmaker,
    user_id: uuid.UUID,
    thread_id: uuid.UUID,
    request_id: str,
    execution_generation: uuid.UUID | str | None = None,
) -> None:
    """Reject work that no longer owns the durable conversation reservation."""

    session: Session = factory()
    try:
        conversation = session.scalar(
            select(Conversation).where(Conversation.id == thread_id, Conversation.user_id == user_id)
        )
        turn = session.scalar(
            select(Turn).where(Turn.conversation_id == thread_id, Turn.request_id == request_id)
        )
        recovery = (conversation.graph_checkpoint or {}).get("recovery", {}) if conversation else {}
        generation_matches = execution_generation is None or recovery.get("execution_generation") == str(execution_generation)
        if (
            conversation is None
            or turn is None
            or turn.execution_status != "in_progress"
            or recovery.get("request_id") != request_id
            or not generation_matches
            or recovery.get("status") != "in_progress"
        ):
            raise ExecutionFenceError("This turn no longer owns the conversation.")
    finally:
        session.close()


def persist_genie_replay_events(
    factory: sessionmaker,
    user_id: uuid.UUID,
    thread_id: uuid.UUID,
    request_id: str,
    execution_generation: uuid.UUID | str,
    snapshot: list[dict[str, Any]],
) -> bool:
    """Persist replay events only while this exact turn still owns the fence."""

    replay_session: Session = factory()
    try:
        with replay_session.begin():
            conversation = replay_session.scalar(
                select(Conversation)
                .where(Conversation.id == thread_id, Conversation.user_id == user_id)
                .with_for_update()
            )
            if conversation is None:
                return False
            recovery = (conversation.graph_checkpoint or {}).get("recovery", {})
            if (
                recovery.get("request_id") != request_id
                or recovery.get("execution_generation") != str(execution_generation)
                or recovery.get("status") != "in_progress"
            ):
                return False
            replay_turn = replay_session.scalar(
                select(Turn)
                .where(
                    Turn.conversation_id == thread_id,
                    Turn.request_id == request_id,
                    Turn.execution_generation == uuid.UUID(str(execution_generation)),
                    Turn.role == "user",
                    Turn.execution_status == "in_progress",
                )
                .with_for_update()
            )
            if replay_turn is None:
                return False
            replay_turn.sanitized_context = {
                **replay_turn.sanitized_context,
                "events": list(snapshot),
            }
            return True
    finally:
        replay_session.close()


def mark_genie_turn_cancelled(
    factory: sessionmaker,
    user_id: uuid.UUID,
    thread_id: uuid.UUID,
    request_id: str,
    execution_generation: uuid.UUID | str,
) -> bool:
    """Finalize cancellation only for the still-owned execution generation."""

    recovery_session: Session = factory()
    try:
        with recovery_session.begin():
            conversation = recovery_session.scalar(
                select(Conversation)
                .where(Conversation.id == thread_id, Conversation.user_id == user_id)
                .with_for_update()
            )
            if conversation is None:
                return False
            recovery = (conversation.graph_checkpoint or {}).get("recovery", {})
            turn = recovery_session.scalar(
                select(Turn)
                .where(
                    Turn.conversation_id == thread_id,
                    Turn.request_id == request_id,
                    Turn.execution_generation == uuid.UUID(str(execution_generation)),
                    Turn.role == "user",
                    Turn.execution_status == "in_progress",
                )
                .with_for_update()
            )
            if (
                recovery.get("request_id") != request_id
                or recovery.get("execution_generation") != str(execution_generation)
                or recovery.get("status") != "in_progress"
                or turn is None
            ):
                return False
            turn.execution_status = "interrupted"
            turn.failure_code = "TURN_CANCELLED"
            turn.completed_at = datetime.now(UTC)
            checkpoint = dict(conversation.graph_checkpoint or {})
            checkpoint["recovery"] = {
                "request_id": request_id,
                "execution_generation": str(execution_generation),
                "status": "interrupted",
                "at": datetime.now(UTC).isoformat(),
            }
            conversation.graph_checkpoint = checkpoint
            return True
    finally:
        recovery_session.close()


class BodyLimitMiddleware:
    """Bound selected request bodies before FastAPI parses them."""

    def __init__(self, app, limits: dict[str, int]):
        self.app = app
        self.limits = limits

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("path") not in self.limits:
            await self.app(scope, receive, send)
            return
        limit = self.limits[scope["path"]]
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        raw_length = headers.get(b"content-length")
        if raw_length is not None:
            try:
                if int(raw_length) > limit:
                    await self._too_large(send)
                    return
            except ValueError:
                await self._bad_length(send)
                return
        # Buffer only the bounded request before invoking FastAPI's parser.
        # This makes chunked and content-length requests share the same limit
        # and guarantees oversized input cannot allocate an account.
        buffered: list[dict] = []
        seen = 0
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                buffered.append(message)
                break
            body = message.get("body", b"")
            seen += len(body)
            if seen > limit:
                await self._too_large(send)
                return
            buffered.append(message)
            if not message.get("more_body", False):
                break

        async def replay_receive():
            if buffered:
                return buffered.pop(0)
            return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, replay_receive, send)

    @staticmethod
    async def _too_large(send) -> None:
        body = b'{"error":{"code":"BODY_TOO_LARGE","message":"Request is too large."}}'
        await send({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    async def _bad_length(send) -> None:
        body = b'{"error":{"code":"INVALID_INPUT","message":"Invalid Content-Length."}}'
        await send({"type": "http.response.start", "status": 400, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": body})


def _principal_dependency(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Principal:
    try:
        return get_principal(request, db, audience=settings.jwt_audience, settings=settings)
    finally:
        db.rollback()


def _profile_principal(principal: Principal = Depends(_principal_dependency)) -> Principal:
    if principal.channel != "member" or not principal.has_scope("profile"):
        raise DomainError("FORBIDDEN", "This credential cannot modify profiles.", 403)
    return principal


def _request_id(request: Request) -> str:
    value = request.headers.get("X-Request-ID", "")
    if 1 <= len(value) <= 128 and all(char.isalnum() or char in "-_.:" for char in value):
        return value
    return str(uuid.uuid4())


def _client_ip(request: Request, settings: Settings) -> str:
    peer = request.client.host if request.client else "unknown"

    def parsed_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
        try:
            return ipaddress.ip_address(value.strip())
        except ValueError:
            return None

    peer_ip = parsed_ip(peer)
    trusted_networks = [ipaddress.ip_network(cidr, strict=False) for cidr in settings.trusted_proxy_cidrs]
    if peer_ip is not None and any(peer_ip in network for network in trusted_networks):
        forwarded_values = [
            item.strip() for item in request.headers.get("X-Forwarded-For", "").split(",") if item.strip()
        ]
        forwarded_ips = [parsed_ip(item) for item in forwarded_values]
        # Reject malformed or ambiguous chains. A trusted proxy may provide a
        # client followed only by configured trusted hops; arbitrary extra
        # values are not accepted as rate-limit identities.
        if forwarded_values and all(item is not None for item in forwarded_ips):
            valid_forwarded_ips = [item for item in forwarded_ips if item is not None]

            def trusted(value: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
                return any(value in network for network in trusted_networks)

            if len(valid_forwarded_ips) == 1 or all(trusted(item) for item in valid_forwarded_ips[1:]):
                return str(valid_forwarded_ips[0])
    return peer


def _allow_rate(db: Session, local: SlidingWindowLimiter, key: str, limit: int) -> bool:
    allowed = database_allow(db, key=key, limit=limit)
    if allowed:
        return True
    # If the shared table is unavailable, the DB helper fails closed. The
    # process limiter remains only a bounded development fallback for a fresh
    # schema during startup, never an additional production quota store.
    return False


def _set_session_cookies(response: Response, token: str, refresh_token: str, settings: Settings) -> None:
    csrf = secrets.token_urlsafe(24)
    response.set_cookie(
        settings.session_cookie_name,
        token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.access_token_minutes * 60,
        path="/",
    )
    response.set_cookie(
        settings.refresh_cookie_name,
        refresh_token,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.refresh_token_minutes * 60,
        path="/",
    )
    response.set_cookie(
        settings.csrf_cookie_name,
        csrf,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.refresh_token_minutes * 60,
        path="/",
    )


def create_app(
    settings: Settings | None = None,
    *,
    db_engine: Engine | None = None,
    session_factory: sessionmaker | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    application_engine = db_engine or build_engine(settings)
    application_session_factory = session_factory or sessionmaker(
        bind=application_engine, autoflush=False, expire_on_commit=False, class_=Session
    )
    eval_limiter = SlidingWindowLimiter(settings.eval_rate_limit_per_minute)
    global_eval_limiter = SlidingWindowLimiter(settings.eval_global_rate_limit_per_minute)
    auth_limiter = SlidingWindowLimiter(settings.auth_rate_limit_per_minute)
    # Each FastAPI application gets its own SDK session manager.  The SDK
    # manager cannot be started twice, which matters for isolated test apps and
    # embedded deployments; keep the module-level server for the frozen tool
    # contract while using a fresh instance for every created application.
    app_mcp = mcp if not mcp._tool_manager.list_tools() else create_mcp_server()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        LOGGER.info("twiggy_startup", extra={"environment": settings.app_env})
        async with app_mcp.session_manager.run():
            yield
        application_engine.dispose()

    app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
    app.state.engine = application_engine
    app.state.session_factory = application_session_factory

    def custom_openapi() -> dict[str, Any]:
        if app.openapi_schema:
            return app.openapi_schema
        schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
        schema.setdefault("components", {}).setdefault("schemas", {})["ProblemResponse"] = {
            "title": "ProblemResponse",
            "type": "object",
            "required": ["error"],
            "properties": {
                "error": {
                    "type": "object",
                    "required": ["code", "message"],
                    "properties": {
                        "code": {"type": "string"},
                        "message": {"type": "string"},
                        "details": {"type": "object"},
                    },
                }
            },
        }
        standard_errors = {
            "401": "Unauthenticated",
            "403": "Forbidden",
            "409": "Conflict",
            "413": "Request body too large",
            "422": "Invalid input",
            "429": "Rate limited",
        }
        for path_item in schema.get("paths", {}).values():
            for operation in path_item.values():
                if not isinstance(operation, dict) or "responses" not in operation:
                    continue
                for code, description in standard_errors.items():
                    operation["responses"][code] = {
                        "description": description,
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ProblemResponse"}}},
                    }
        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi  # type: ignore[method-assign]
    app.add_middleware(
        BodyLimitMiddleware,
        limits={
            "/api/eval/token": settings.eval_max_body_bytes,
            "/api/auth/signup": settings.auth_max_body_bytes,
            "/api/auth/login": settings.auth_max_body_bytes,
        },
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", settings.csrf_header_name, "X-Request-ID"],
    )

    @app.middleware("http")
    async def correlation_middleware(request: Request, call_next):
        request_id = _request_id(request)
        try:
            response = await call_next(request)
        except Exception as exc:
            LOGGER.error(
                "unhandled_request",
                extra={"request_id": request_id, "error_type": type(exc).__name__},
            )
            return JSONResponse(
                status_code=500,
                content={"error": {"code": "INTERNAL", "message": "Internal server error."}},
            )
        response.headers["X-Request-ID"] = request_id
        return response

    @app.exception_handler(DomainError)
    async def domain_error_handler(_: Request, exc: DomainError):
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_: Request, exc: HTTPException):
        status_codes = {
            401: "UNAUTHENTICATED",
            403: "FORBIDDEN",
            409: "CONFLICT",
            413: "BODY_TOO_LARGE",
            422: "INVALID_INPUT",
            429: "RATE_LIMITED",
        }
        code = status_codes.get(exc.status_code, "HTTP_ERROR")
        details: dict[str, object] = {}
        if isinstance(exc.detail, dict):
            detail_code = exc.detail.get("code")
            detail_message = exc.detail.get("message")
            if isinstance(detail_code, str):
                code = detail_code
            message = detail_message if isinstance(detail_message, str) else "Request failed."
            raw_details = exc.detail.get("details")
            if isinstance(raw_details, dict):
                details = raw_details
        else:
            message = str(exc.detail)
        return JSONResponse(
            status_code=exc.status_code,
            headers=dict(exc.headers or {}),
            content={"error": {"code": code, "message": message, "details": details}},
        )

    @app.exception_handler(IntegrityError)
    async def integrity_error_handler(request: Request, exc: IntegrityError):
        LOGGER.warning("integrity_conflict", extra={"request_id": _request_id(request)})
        return JSONResponse(
            status_code=409,
            content={"error": {"code": "CONFLICT", "message": "The requested resource conflicts with existing data."}},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError):
        fields = []
        for error in exc.errors():
            location = [str(item) for item in error.get("loc", ())]
            sensitive = any(item.lower() in {"password", "token", "authorization"} for item in location)
            fields.append(
                {
                    "loc": location,
                    "msg": "Invalid sensitive field." if sensitive else str(error.get("msg", "Invalid value.")),
                    "type": str(error.get("type", "value_error")),
                }
            )
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "INVALID_INPUT",
                    "message": "Request validation failed.",
                    "details": {"fields": fields},
                }
            },
        )

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok", "version": app.version}

    @app.get("/health/ready")
    def ready(db: Session = Depends(get_db)) -> Any:
        try:
            check_database(db)
        except SQLAlchemyError:
            return JSONResponse(status_code=503, content={"status": "degraded", "database": "unavailable"})
        return {"status": "ok", "database": "ok", "version": app.version}

    @app.post("/api/auth/signup", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
    def signup(payload: SignupRequest, request: Request, response: Response, db: Session = Depends(get_db)):
        if not _allow_rate(
            db, auth_limiter, f"auth:signup:{_client_ip(request, settings)}", settings.auth_rate_limit_per_minute
        ):
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": "60"},
                content={"error": {"code": "RATE_LIMITED", "message": "Try again later."}},
            )
        try:
            token, refresh_token = create_member_session_tokens(
                db, payload.profile, str(payload.email), payload.password, settings
            )
        except IntegrityError as exc:
            db.rollback()
            raise DomainError("EMAIL_IN_USE", "Unable to create account with those credentials.", 409) from exc
        _set_session_cookies(response, token, refresh_token, settings)
        return TokenResponse(token=token)

    @app.post("/api/auth/login", response_model=TokenResponse)
    def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
        if not _allow_rate(
            db, auth_limiter, f"auth:login:{_client_ip(request, settings)}", settings.auth_rate_limit_per_minute
        ):
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": "60"},
                content={"error": {"code": "RATE_LIMITED", "message": "Try again later."}},
            )
        token, refresh_token = authenticate_member_session_tokens(db, str(payload.email), payload.password, settings)
        _set_session_cookies(response, token, refresh_token, settings)
        return TokenResponse(token=token)

    @app.post("/api/auth/refresh", status_code=204)
    def refresh_session(
        request: Request,
        response: Response,
        db: Session = Depends(get_db),
    ) -> Response:
        principal = get_refresh_principal(request, db, settings)
        enforce_cookie_csrf(request, principal, settings)
        token, refresh_token = rotate_member_session_tokens(db, principal, settings)
        _set_session_cookies(response, token, refresh_token, settings)
        response.status_code = status.HTTP_204_NO_CONTENT
        return response

    @app.post("/api/auth/logout", status_code=204)
    def logout(
        request: Request,
        response: Response,
        principal: Principal = Depends(_principal_dependency),
        db: Session = Depends(get_db),
    ) -> Response:
        enforce_cookie_csrf(request, principal, settings)
        revoke_session(db, principal)
        db.commit()
        response.status_code = status.HTTP_204_NO_CONTENT
        response.delete_cookie(settings.session_cookie_name, path="/")
        response.delete_cookie(settings.refresh_cookie_name, path="/")
        response.delete_cookie(settings.csrf_cookie_name, path="/")
        return response

    @app.post("/api/eval/token", response_model=TokenResponse)
    def eval_token(payload: ProfileInput, request: Request, response: Response, db: Session = Depends(get_db)):
        key = _client_ip(request, settings)
        if not _allow_rate(db, eval_limiter, f"eval:ip:{key}", settings.eval_rate_limit_per_minute) or not _allow_rate(
            db, global_eval_limiter, "eval:global", settings.eval_global_rate_limit_per_minute
        ):
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": "60"},
                content={"error": {"code": "RATE_LIMITED", "message": "Try again later."}},
            )
        token = create_eval_token(db, payload, settings)
        response.headers["Cache-Control"] = "no-store"
        return TokenResponse(token=token)

    @app.get("/api/profile", response_model=ProfileView)
    def get_profile(principal: Principal = Depends(_profile_principal), db: Session = Depends(get_db)):
        return profile_view(db, principal.user_id)

    @app.patch("/api/profile", response_model=ProfileView)
    def patch_profile(
        payload: ProfilePatch,
        request: Request,
        principal: Principal = Depends(_profile_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return update_profile(db, principal.user_id, payload)

    @app.post("/api/addresses", response_model=dict, status_code=status.HTTP_201_CREATED)
    def post_address(
        payload: AddressCreate,
        request: Request,
        principal: Principal = Depends(_profile_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return add_address(db, principal.user_id, payload)

    @app.get("/api/addresses", response_model=AddressList)
    def get_addresses(principal: Principal = Depends(_profile_principal), db: Session = Depends(get_db)):
        return {"items": list_addresses(db, principal.user_id)}

    @app.patch("/api/addresses/{address_id}", response_model=dict)
    def patch_address(
        address_id: uuid.UUID,
        payload: AddressUpdate,
        request: Request,
        principal: Principal = Depends(_profile_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return update_address(db, principal.user_id, address_id, payload)

    @app.delete("/api/addresses/{address_id}", status_code=status.HTTP_204_NO_CONTENT)
    def remove_address(
        address_id: uuid.UUID,
        request: Request,
        principal: Principal = Depends(_profile_principal),
        db: Session = Depends(get_db),
    ) -> Response:
        enforce_cookie_csrf(request, principal, settings)
        delete_address(db, principal.user_id, address_id)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.put("/api/profile/address", response_model=ProfileView)
    def put_address(
        payload: AddressSelectionRequest,
        request: Request,
        principal: Principal = Depends(_profile_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return select_address(db, principal.user_id, payload.address_id, payload.expected_version)

    @app.post("/api/auth/mcp-token", response_model=TokenResponse)
    def mcp_token(
        payload: MCPTokenRequest,
        request: Request,
        principal: Principal = Depends(_principal_dependency),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return TokenResponse(token=issue_mcp_token(db, principal, payload.channel, settings))

    def commerce_principal(principal: Principal = Depends(_principal_dependency)) -> Principal:
        if not principal.has_scope("api"):
            raise DomainError("FORBIDDEN", "This credential cannot use REST commerce operations.", 403)
        return principal

    @app.get("/api/restaurants", response_model=dict)
    def restaurants(
        filters: Filters = Depends(), principal: Principal = Depends(commerce_principal), db: Session = Depends(get_db)
    ):
        return search_restaurants(db, principal.user_id, filters)

    @app.get("/api/restaurants/{restaurant_id}/menu", response_model=dict)
    def menu(
        restaurant_id: str,
        filters: Filters = Depends(),
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        return get_menu(db, principal.user_id, restaurant_id, filters)

    @app.post("/api/restaurants/search-dishes", response_model=dict)
    def dish_search(
        payload: SearchDishesRequest, principal: Principal = Depends(commerce_principal), db: Session = Depends(get_db)
    ):
        return search_dishes(db, principal.user_id, payload.quantity, payload.filters, payload.replacing_dish_id)

    @app.get("/api/cart", response_model=dict)
    def cart(principal: Principal = Depends(commerce_principal), db: Session = Depends(get_db)):
        return view_cart(db, principal.user_id)

    @app.post("/api/cart/items", response_model=dict)
    def cart_items(
        payload: CartItemInput,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        if principal.auth_method == "cookie":
            enforce_cookie_csrf(request, principal, settings)
        return mutate_cart(db, principal.user_id, payload)

    @app.post("/api/cart/reset", response_model=dict)
    def cart_reset(
        payload: CartResetRequest,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        if principal.auth_method == "cookie":
            enforce_cookie_csrf(request, principal, settings)
        return reset_cart(db, principal.user_id, payload.expected_version)

    @app.post("/api/cart/constraints/challenge", response_model=dict)
    def constraint_challenge(
        payload: ConstraintChallengeRequest,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return create_constraint_challenge(db, principal, payload.expected_version, payload.patch)

    @app.post("/api/cart/constraints/revise", response_model=dict)
    def constraint_revision(
        payload: ConstraintRevisionRequest,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return apply_constraint_revision(db, principal, payload.expected_version, payload.patch, payload.action_nonce)

    @app.post("/api/cart/budget-override/challenge", response_model=dict)
    def budget_challenge(
        payload: BudgetOverrideChallengeRequest,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        patch = Constraints(max_total=payload.new_default_limit)
        return create_constraint_challenge(db, principal, payload.expected_version, patch, purpose="default_override")

    @app.post("/api/cart/budget-override", response_model=dict)
    def budget_override(
        payload: BudgetOverrideRequest,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return apply_budget_override(
            db, principal, payload.expected_version, payload.new_default_limit, payload.action_nonce
        )

    @app.post("/api/orders/preview", response_model=dict)
    def order_preview(
        payload: PreviewRequest,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return preview_order(db, principal, payload.constraints, payload.expected_version)

    @app.get("/api/actions/pending", response_model=dict)
    def actions_pending(principal: Principal = Depends(commerce_principal), db: Session = Depends(get_db)):
        return pending_actions(db, principal)

    @app.post("/api/confirmations/challenge", response_model=dict)
    def confirmation_challenge(
        payload: ConfirmationChallengeRequest,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return issue_confirmation_action(db, principal, payload.confirmation_id, payload.stage)

    @app.post("/api/confirmations/approve", response_model=dict)
    def confirmation_approve(
        payload: ConfirmationActionRequest,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return approve_confirmation(db, principal, payload.confirmation_id, payload.stage, payload.action_nonce)

    @app.post("/api/confirmations/decline", response_model=dict)
    def confirmation_decline(
        payload: ConfirmationActionRequest,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return decline_confirmation(db, principal, payload.confirmation_id, payload.action_nonce)

    @app.post("/api/orders", response_model=dict, status_code=201)
    def create_order(
        payload: PlaceOrderRequest,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return place_order(db, principal, payload.confirmation_id, payload.high_value_ack, payload.request_id)

    @app.get("/api/orders", response_model=dict)
    def orders(
        limit: int = 25,
        offset: int = 0,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        if limit < 1 or limit > 100 or offset < 0:
            raise DomainError("INVALID_INPUT", "Invalid order page.")
        return list_orders(db, principal.user_id, limit, offset)

    @app.get("/api/orders/by-confirmation", response_model=dict)
    def order_by_confirmation(
        request: Request, principal: Principal = Depends(commerce_principal), db: Session = Depends(get_db)
    ):
        token = request.headers.get("X-Confirmation-Id")
        if not token:
            raise DomainError("NOT_FOUND", "Order not found.", 404)
        return track_order(db, principal.user_id, confirmation_token=token)

    @app.get("/api/orders/{order_id}", response_model=dict)
    def order(order_id: uuid.UUID, principal: Principal = Depends(commerce_principal), db: Session = Depends(get_db)):
        return get_order(db, principal.user_id, order_id)

    @app.post("/api/orders/{order_id}/cancel", response_model=dict)
    def cancel(
        order_id: uuid.UUID,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        if principal.auth_method == "cookie":
            enforce_cookie_csrf(request, principal, settings)
        return cancel_order(db, principal.user_id, order_id)

    @app.get("/api/orders/{order_id}/events")
    def order_events(
        order_id: uuid.UUID,
        request: Request,
        principal: Principal = Depends(commerce_principal),
        db: Session = Depends(get_db),
    ):
        order_data = get_order(db, principal.user_id, order_id)
        last = int(request.headers.get("Last-Event-ID", "0") or "0")
        events = [event for event in order_data["events"] if event["seq"] > last]

        def stream():
            for event in events:
                import json

                yield f"event: status\nid: {event['seq']}\ndata: {json.dumps(event, separators=(',', ':'))}\n\n"
            yield ": heartbeat\n\n"

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )

    def genie_browser_principal(principal: Principal = Depends(_principal_dependency)) -> Principal:
        if principal.channel != "member" or not principal.has_scope("api"):
            raise DomainError("FORBIDDEN", "Genie requires an authenticated browser session.", 403)
        return principal

    def _thread(db: Session, user_id: uuid.UUID, thread_id: uuid.UUID, *, lock: bool = False) -> Conversation:
        query = select(Conversation).where(Conversation.id == thread_id, Conversation.user_id == user_id)
        if lock:
            query = query.with_for_update()
        row = db.scalar(query)
        if row is None:
            raise DomainError("NOT_FOUND", "Conversation not found.", 404)
        return row

    @app.post("/api/genie/threads", response_model=dict, status_code=status.HTTP_201_CREATED)
    def create_genie_thread(
        request: Request, principal: Principal = Depends(genie_browser_principal), db: Session = Depends(get_db)
    ):
        enforce_cookie_csrf(request, principal, settings)
        with db.begin():
            row = Conversation(user_id=principal.user_id, graph_checkpoint={"phase": "discovering"}, version=1)
            db.add(row)
            db.flush()
            return {"thread_id": str(row.id), "version": row.version, "messages": []}

    @app.get("/api/genie/threads", response_model=dict)
    def list_genie_threads(principal: Principal = Depends(genie_browser_principal), db: Session = Depends(get_db)):
        rows = db.scalars(
            select(Conversation).where(Conversation.user_id == principal.user_id).order_by(Conversation.id.desc())
        ).all()
        return {"items": [{"thread_id": str(row.id), "version": row.version} for row in rows]}

    @app.get("/api/genie/threads/{thread_id}", response_model=dict)
    def get_genie_thread(
        thread_id: uuid.UUID, principal: Principal = Depends(genie_browser_principal), db: Session = Depends(get_db)
    ):
        row = _thread(db, principal.user_id, thread_id)
        turns = db.scalars(select(Turn).where(Turn.conversation_id == row.id).order_by(Turn.sequence)).all()
        return {
            "thread_id": str(row.id),
            "version": row.version,
            "messages": [
                {
                    "sequence": turn.sequence,
                    "role": turn.role,
                    "text": turn.sanitized_context.get("text", ""),
                    "events": turn.sanitized_context.get("events", []),
                }
                for turn in turns
            ],
        }

    @app.get("/api/genie/threads/{thread_id}/events")
    def replay_genie_events(
        thread_id: uuid.UUID,
        request: Request,
        principal: Principal = Depends(genie_browser_principal),
        db: Session = Depends(get_db),
    ):
        row = _thread(db, principal.user_id, thread_id)
        try:
            after = max(0, int(request.headers.get("Last-Event-ID", "0")))
        except ValueError:
            after = 0
        replay: list[dict[str, Any]] = []
        seq = 0
        turns = db.scalars(select(Turn).where(Turn.conversation_id == row.id).order_by(Turn.sequence)).all()
        for turn in turns:
            if turn.role == "user" and turn.execution_status == "completed":
                continue
            for event in turn.sanitized_context.get("events", []):
                seq += 1
                if seq > after:
                    replay.append({"seq": seq, **event})

        def replay_stream():
            for event in replay:
                body = {
                    "version": 1,
                    "thread_id": str(thread_id),
                    "seq": event["seq"],
                    "kind": event["kind"],
                    "data": event.get("data", {}),
                }
                yield f"id: {event['seq']}\nevent: {event['kind']}\ndata: {json.dumps(body, separators=(',', ':'))}\n\n"
            yield ": heartbeat\n\n"

        return StreamingResponse(
            replay_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/genie/threads/{thread_id}/turn")
    async def genie_turn(
        thread_id: uuid.UUID,
        payload: ChatTurnRequest,
        request: Request,
        principal: Principal = Depends(genie_browser_principal),
    ):
        enforce_cookie_csrf(request, principal, settings)
        factory = app.state.session_factory
        # Resolve ownership before returning a StreamingResponse.  Otherwise
        # an authorization failure can be deferred until the first iterator
        # read, after headers have already been sent to the browser.
        preflight = factory()
        try:
            with preflight.begin():
                _thread(preflight, principal.user_id, thread_id)
        finally:
            preflight.close()
        replay_events: list[dict[str, Any]] | None = None

        async def stream():
            nonlocal replay_events
            session: Session = factory()
            try:
                with session.begin():
                    conversation = _thread(session, principal.user_id, thread_id, lock=True)
                    existing = session.scalars(
                        select(Turn).where(Turn.conversation_id == conversation.id).order_by(Turn.sequence)
                    ).all()
                    request_digest = _turn_request_digest(payload.request_id, payload.text)
                    existing_request = next((turn for turn in existing if turn.request_id == payload.request_id), None)
                    if existing_request is not None and existing_request.request_digest != request_digest:
                        raise DomainError("REQUEST_ID_CONFLICT", "Request ID was already used with different input.", 409)
                    for prior in existing:
                        if (
                            prior.role == "assistant"
                            and prior.sanitized_context.get("request_id") == payload.request_id
                            and prior.execution_status == "completed"
                        ):
                            replay_events = list(prior.sanitized_context.get("events", []))
                            break
                    if replay_events is not None:
                        pass
                    else:
                        active_other = next(
                            (
                                prior
                                for prior in existing
                                if prior.role == "user"
                                and prior.request_id != payload.request_id
                                and prior.execution_status == "in_progress"
                            ),
                            None,
                        )
                        if active_other is not None:
                            age = (datetime.now(UTC) - (active_other.started_at or active_other.created_at)).total_seconds()
                            if age > 120:
                                active_other.execution_status = "interrupted"
                                active_other.failure_code = "ABANDONED_TURN_RECOVERED"
                                active_other.completed_at = datetime.now(UTC)
                            else:
                                raise DomainError("TURN_IN_PROGRESS", "Another turn is already running for this conversation.", 409)
                    if existing_request is not None and existing_request.execution_status == "in_progress":
                        raise DomainError("TURN_IN_PROGRESS", "This turn is already running; reconnect with its request ID.", 409)
                    if replay_events is None:
                        turn_sequence = conversation.version
                        execution_generation = uuid.uuid4()
                        conversation.version += 1
                        history = [
                            {
                                "role": "user" if prior.role == "user" else "assistant",
                                "content": prior.sanitized_context.get("text", ""),
                            }
                            for prior in existing
                            if prior.role in {"user", "assistant"}
                        ]
                        checkpoint = dict(conversation.graph_checkpoint or {})
                        checkpoint["recovery"] = {
                            "request_id": payload.request_id,
                            "execution_generation": str(execution_generation),
                            "status": "in_progress",
                            "started_at": datetime.now(UTC).isoformat(),
                        }
                        conversation.graph_checkpoint = checkpoint
                        if existing_request is not None and existing_request.execution_status in {"failed", "interrupted"}:
                            existing_request.sanitized_context = {"text": payload.text, "request_id": payload.request_id}
                            existing_request.request_digest = request_digest
                            existing_request.execution_status = "in_progress"
                            existing_request.failure_code = None
                            existing_request.started_at = datetime.now(UTC)
                            existing_request.completed_at = None
                            existing_request.execution_generation = execution_generation
                        else:
                            session.add(
                                Turn(
                                    conversation_id=conversation.id,
                                    sequence=turn_sequence,
                                    role="user",
                                    sanitized_context={"text": payload.text, "request_id": payload.request_id},
                                    request_id=payload.request_id,
                                    request_digest=request_digest,
                                    execution_generation=execution_generation,
                                    execution_status="in_progress",
                                    started_at=datetime.now(UTC),
                                )
                            )
                        profile = profile_view(session, principal.user_id)
                        usual = preference_context(session, principal.user_id)
                        if usual:
                            profile["usual"] = usual
                if replay_events is not None:
                    for sequence, event in enumerate(replay_events, start=1):
                        body = {
                            "version": 1,
                            "thread_id": str(thread_id),
                            "seq": sequence,
                            "kind": event["kind"],
                            "data": event.get("data", {}),
                        }
                        yield f"id: {sequence}\nevent: {event['kind']}\ndata: {json.dumps(body, separators=(',', ':'))}\n\n"
                    return
                token_session = factory()
                try:
                    token = issue_mcp_token(
                        token_session,
                        principal,
                        "genie",
                        settings,
                        execution_thread_id=thread_id,
                        execution_generation=execution_generation,
                    )
                    token_session.commit()
                finally:
                    token_session.close()
                events: list[dict[str, Any]] = [{"kind": "turn_start", "data": {"turn_id": str(uuid.uuid4())}}]

                def persist_replayable_events(snapshot: list[dict[str, Any]]) -> None:
                    persist_genie_replay_events(
                        factory,
                        principal.user_id,
                        thread_id,
                        payload.request_id,
                        execution_generation,
                        snapshot,
                    )

                def sse(event: dict[str, Any], sequence: int) -> str:
                    body = {"version": 1, "thread_id": str(thread_id), "seq": sequence, "kind": event["kind"], "data": event.get("data", {})}
                    return f"id: {sequence}\nevent: {event['kind']}\ndata: {json.dumps(body, separators=(',', ':'))}\n\n"

                persist_replayable_events(events)
                yield sse(events[0], 1)
                event_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=64)

                def emit(kind: str, data: dict[str, Any]) -> None:
                    event = {"kind": kind, "data": data}
                    if event_queue.full():
                        try:
                            event_queue.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    event_queue.put_nowait(event)

                execution_status = "completed"
                fence_lost = False
                last_emitted = 1
                task: asyncio.Task[Any] | None = None

                async def assert_execution_fence() -> None:
                    await asyncio.to_thread(
                        assert_turn_execution_fence,
                        factory,
                        principal.user_id,
                        thread_id,
                        payload.request_id,
                        execution_generation,
                    )

                try:
                    agent = GenieAgent(
                        settings,
                        token=token,
                        profile=profile,
                        checkpoint=checkpoint,
                        emit=emit,
                        assert_execution_fence=assert_execution_fence,
                    )
                    task = asyncio.create_task(
                        agent.run(
                            thread_id=str(thread_id), turn_sequence=turn_sequence, text=payload.text,
                            request_id=payload.request_id, history=history,
                            execution_generation=str(execution_generation),
                        )
                    )
                    while not task.done():
                        try:
                            event = await asyncio.wait_for(event_queue.get(), timeout=0.2)
                        except TimeoutError:
                            continue
                        events.append(event)
                        persist_replayable_events(events)
                        yield sse(event, len(events))
                        last_emitted = len(events)
                    result = await task
                    while not event_queue.empty():
                        event = event_queue.get_nowait()
                        events.append(event)
                        persist_replayable_events(events)
                        yield sse(event, len(events))
                        last_emitted = len(events)
                    checkpoint = result.get("checkpoint", checkpoint)
                except ExecutionFenceError:
                    execution_status = "interrupted"
                    fence_lost = True
                    events.append(
                        {
                            "kind": "recoverable_error",
                            "data": {
                                "code": "TURN_SUPERSEDED",
                                "message": "This turn was superseded before it could complete.",
                            },
                        }
                    )
                except (ProviderConfigurationError, ProviderFailure) as exc:
                    execution_status = "failed"
                    provider_evidence = getattr(exc, "telemetry", {})
                    events.extend(
                        [
                            {
                                "kind": "recoverable_error",
                                "data": {
                                    "code": "PROVIDER_UNAVAILABLE",
                                    "message": str(exc),
                                    "provider_evidence": provider_evidence,
                                },
                            },
                            {
                                "kind": "assistant_text_delta",
                                "data": {"text": "Genie is temporarily unavailable. I could not verify the final cart state; please reload it before retrying."},
                            },
                        ]
                    )
                    checkpoint = {**checkpoint, "phase": "discovering"}
                except asyncio.CancelledError:
                    execution_status = "interrupted"
                    if task is not None and not task.done():
                        task.cancel()
                    mark_genie_turn_cancelled(
                        factory,
                        principal.user_id,
                        thread_id,
                        payload.request_id,
                        execution_generation,
                    )
                    raise
                except Exception as exc:
                    execution_status = "failed"
                    guidance = _address_required_guidance(exc)
                    if guidance is None:
                        LOGGER.exception(
                            "genie_turn_failed", extra={"thread_id": str(thread_id), "user_id": str(principal.user_id)}
                        )
                        guidance_code = "RECOVERABLE_ERROR"
                        guidance = "I could not complete that turn. Reload the cart or order state before retrying."
                    else:
                        guidance_code = "ADDRESS_REQUIRED"
                    events.extend(
                        [
                            {
                                "kind": "recoverable_error",
                                "data": {
                                    "code": guidance_code,
                                    "message": guidance,
                                },
                            },
                            {
                                "kind": "assistant_text_delta",
                                "data": {"text": guidance},
                            },
                        ]
                    )
                    checkpoint = {**checkpoint, "phase": "discovering"}
                while last_emitted < len(events):
                    last_emitted += 1
                    persist_replayable_events(events[:last_emitted])
                    yield sse(events[last_emitted - 1], last_emitted)
                with session.begin():
                    conversation = _thread(session, principal.user_id, thread_id, lock=True)
                    current_recovery = (conversation.graph_checkpoint or {}).get("recovery", {})
                    if (
                        fence_lost
                        or current_recovery.get("request_id") != payload.request_id
                        or current_recovery.get("execution_generation") != str(execution_generation)
                    ):
                        # A newer turn owns the checkpoint.  The abandoned
                        # executor may finish its stream, but it must not
                        # overwrite the newer state or append an assistant turn.
                        return
                    user_turn = session.scalar(
                        select(Turn).where(Turn.conversation_id == conversation.id, Turn.request_id == payload.request_id)
                    )
                    if user_turn is not None:
                        user_turn.execution_status = execution_status
                        user_turn.completed_at = datetime.now(UTC)
                    assistant_sequence = conversation.version
                    conversation.version += 1
                    conversation.graph_checkpoint = checkpoint
                    recovery_checkpoint = dict(checkpoint)
                    recovery_checkpoint["recovery"] = {
                        "request_id": payload.request_id,
                        "execution_generation": str(execution_generation),
                        "status": "completed" if execution_status == "completed" else execution_status,
                        "at": datetime.now(UTC).isoformat(),
                    }
                    conversation.graph_checkpoint = recovery_checkpoint
                    text_parts = [
                        event.get("data", {}).get("text", "")
                        for event in events
                        if event.get("kind") == "assistant_text_delta"
                    ]
                    session.add(
                        Turn(
                            conversation_id=conversation.id,
                            sequence=assistant_sequence,
                            role="assistant",
                            sanitized_context={
                                "text": " ".join(part for part in text_parts if part),
                                "request_id": payload.request_id,
                                "events": events,
                                "provider": checkpoint.get("provider"),
                                "model": checkpoint.get("model"),
                            },
                            request_id=None,
                            request_digest=None,
                            execution_status="completed" if execution_status == "completed" else execution_status,
                            completed_at=datetime.now(UTC),
                        )
                    )
            finally:
                session.close()

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )

    @app.post("/api/chat/turns")
    async def chat_turn_alias(
        payload: ChatTurnRequest,
        request: Request,
        principal: Principal = Depends(genie_browser_principal),
        db: Session = Depends(get_db),
    ):
        """Compatibility adapter for the approved `/api/chat/turns` contract."""
        enforce_cookie_csrf(request, principal, settings)
        thread_id = payload.conversation_id
        if thread_id is None:
            with db.begin():
                row = Conversation(user_id=principal.user_id, graph_checkpoint={"phase": "discovering"}, version=1)
                db.add(row)
                db.flush()
                thread_id = row.id
        return await genie_turn(thread_id, payload, request, principal)

    def _pending_genie_confirmation(db: Session, user_id: uuid.UUID, thread_id: uuid.UUID) -> str | None:
        row = _thread(db, user_id, thread_id)
        token = row.graph_checkpoint.get("pending_confirmation")
        if token:
            return str(token)
        # A stream can finish after the browser has received the preview event
        # but before the checkpoint write is visible to the approval request.
        # Recover the authoritative open handle from the user's current cart;
        # never accept a confirmation from another cart or user.
        cart = db.scalar(select(Cart).where(Cart.user_id == user_id))
        if cart is None:
            return None
        confirmation = db.scalar(
            select(Confirmation)
            .where(
                Confirmation.user_id == user_id,
                Confirmation.cart_id == cart.id,
                Confirmation.cart_version == cart.version,
                Confirmation.channel == "genie",
                Confirmation.consumed_at.is_(None),
                Confirmation.revoked_at.is_(None),
                Confirmation.expires_at > datetime.now(UTC),
            )
            .order_by(Confirmation.created_at.desc())
        )
        if confirmation is None or not confirmation.handle_ciphertext:
            return None
        return _open_handle(confirmation.handle_ciphertext)

    @app.post("/api/genie/threads/{thread_id}/approval/challenge", response_model=dict)
    def genie_approval_challenge(
        thread_id: uuid.UUID,
        payload: GenieApprovalRequest,
        request: Request,
        principal: Principal = Depends(genie_browser_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        confirmation = _pending_genie_confirmation(db, principal.user_id, thread_id)
        if confirmation is None:
            raise DomainError("CONFIRMATION_INVALID", "There is no active Genie preview.", 409)
        db.rollback()
        return issue_genie_approval_action(db, principal, confirmation, payload.stage)

    @app.post("/api/genie/threads/{thread_id}/approval", response_model=dict)
    async def genie_approval_commit(
        thread_id: uuid.UUID,
        payload: GenieApprovalCommitRequest,
        request: Request,
        principal: Principal = Depends(genie_browser_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        confirmation = _pending_genie_confirmation(db, principal.user_id, thread_id)
        if confirmation is None:
            raise DomainError("CONFIRMATION_INVALID", "There is no active Genie preview.", 409)
        db.rollback()
        result = approve_genie_confirmation(
            db,
            principal,
            confirmation,
            payload.stage,
            payload.action_nonce,
        )
        # Placement is a deterministic consequence of the browser approval;
        # it does not require another LLM turn to reinterpret "yes".
        _thread(db, principal.user_id, thread_id)
        confirmation_row = db.scalar(
            select(Confirmation).where(
                Confirmation.user_id == principal.user_id,
                Confirmation.id_digest == hashlib.sha256(confirmation.encode()).hexdigest(),
            )
        )
        if confirmation_row is not None and (payload.stage == "high" or confirmation_row.summary.get("total", 0) <= 2000):
            db.rollback()
            token_session = app.state.session_factory()
            try:
                delegated_token = issue_mcp_token(token_session, principal, "genie", settings)
                token_session.commit()
            finally:
                token_session.close()
            try:
                order = await call_authenticated_mcp_tool(
                    settings,
                    delegated_token,
                    "place_order",
                    {
                        "confirmation_id": confirmation,
                        "request_id": f"browser:{thread_id}:{confirmation}:{payload.stage}",
                    },
                )
            except ToolFailure as exc:
                raise DomainError(exc.code, exc.message, 409, exc.details) from exc
            db.rollback()
            with db.begin():
                locked = _thread(db, principal.user_id, thread_id, lock=True)
                checkpoint = dict(locked.graph_checkpoint or {})
                checkpoint.pop("pending_confirmation", None)
                checkpoint["last_order_id"] = str(order["order_id"])
                checkpoint["phase"] = "discovering"
                locked.graph_checkpoint = checkpoint
                locked.version += 1
            result.update({"placed": True, "order": order})
        elif confirmation_row is not None and payload.stage == "normal" and confirmation_row.summary.get("total", 0) > 2000:
            # The first approval is intentionally retained; the browser must
            # explicitly perform the second high-value approval before placement.
            result.update({"placed": False, "requires_high": True})
        return result

    @app.post("/api/genie/threads/{thread_id}/revision/challenge", response_model=dict)
    def genie_revision_challenge(
        thread_id: uuid.UUID,
        request: Request,
        principal: Principal = Depends(genie_browser_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        row = _thread(db, principal.user_id, thread_id)
        action = row.graph_checkpoint.get("pending_action")
        if not isinstance(action, dict) or not action.get("action_nonce"):
            raise DomainError("ACTION_INVALID", "There is no active revision proposal.", 409)
        kind = action.get("kind")
        purpose = action.get("purpose")
        if kind not in {"budget_override", "constraint_revision"}:
            raise DomainError("ACTION_INVALID", "Unsupported revision proposal.", 409)
        expected_purpose = "default_override" if kind == "budget_override" else "constraint_revision"
        if purpose != expected_purpose:
            raise DomainError("ACTION_INVALID", "Revision proposal purpose is invalid.", 409)
        proposal = (
            {"new_default_limit": action.get("new_default_limit")}
            if kind == "budget_override"
            else dict(action.get("patch", {}))
        )
        return {
            "action_nonce": action["action_nonce"],
            "kind": kind,
            "purpose": purpose,
            "expected_version": action.get("expected_version"),
            "proposal": proposal,
        }

    @app.post("/api/genie/threads/{thread_id}/revision", response_model=dict)
    def genie_revision_commit(
        thread_id: uuid.UUID,
        payload: GenieRevisionCommitRequest,
        request: Request,
        principal: Principal = Depends(genie_browser_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        row = _thread(db, principal.user_id, thread_id)
        action = row.graph_checkpoint.get("pending_action")
        if not isinstance(action, dict) or not action.get("action_nonce"):
            raise DomainError("ACTION_INVALID", "There is no active revision proposal.", 409)
        expected_version = int(action["expected_version"])
        expected_purpose = "default_override" if action.get("kind") == "budget_override" else "constraint_revision"
        expected_proposal = (
            {"new_default_limit": action.get("new_default_limit")}
            if action.get("kind") == "budget_override"
            else dict(action.get("patch", {}))
        )
        if (
            payload.action_nonce != action.get("action_nonce")
            or payload.expected_version != expected_version
            or payload.purpose != expected_purpose
            or payload.proposal != expected_proposal
        ):
            raise DomainError("ACK_INVALID", "The browser authorization does not match the reviewed proposal.", 409)
        # As in ``genie_decline``: end the read above so the service can open its
        # own locking transaction instead of failing with HTTP 500.
        db.rollback()
        if action.get("kind") == "budget_override":
            cart = apply_budget_override(db, principal, expected_version, int(payload.proposal["new_default_limit"]), payload.action_nonce)
        elif action.get("kind") == "constraint_revision":
            patch = Constraints.model_validate(payload.proposal)
            cart = apply_constraint_revision(db, principal, expected_version, patch, payload.action_nonce)
        else:
            raise DomainError("ACTION_INVALID", "Unsupported revision proposal.", 409)
        with db.begin():
            locked = _thread(db, principal.user_id, thread_id, lock=True)
            checkpoint = dict(locked.graph_checkpoint or {})
            checkpoint.pop("pending_action", None)
            if action.get("kind") == "constraint_revision":
                # The agent resends these every turn and the service only tightens,
                # so a stale copy would silently undo the approved revision.
                active = {**dict(checkpoint.get("active_constraints") or {}), **payload.proposal}
                checkpoint["active_constraints"] = {key: value for key, value in active.items() if value is not None}
            checkpoint["phase"] = "discovering"
            locked.graph_checkpoint = checkpoint
            locked.version += 1
        return {"applied": True, "cart": cart}

    @app.post("/api/genie/threads/{thread_id}/decline", response_model=dict)
    def genie_decline(
        thread_id: uuid.UUID,
        request: Request,
        principal: Principal = Depends(genie_browser_principal),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        confirmation = _pending_genie_confirmation(db, principal.user_id, thread_id)
        if confirmation is None:
            return {"revoked": True, "already_revoked": True}
        # `_pending_genie_confirmation` performs a read on this session. End
        # that implicit transaction before the service opens its authoritative
        # locking transaction, otherwise SQLAlchemy raises ``transaction
        # already begun`` and the browser decline returns HTTP 500.
        db.rollback()
        result = decline_genie_confirmation(db, principal, confirmation)
        with db.begin():
            row = _thread(db, principal.user_id, thread_id, lock=True)
            checkpoint = dict(row.graph_checkpoint or {})
            checkpoint.pop("pending_confirmation", None)
            checkpoint["phase"] = "discovering"
            checkpoint["declined_at"] = datetime.now(UTC).isoformat()
            row.graph_checkpoint = checkpoint
            row.version += 1
        return result

    mcp_app = build_mcp_app(settings, session_factory=application_session_factory, mcp_server=app_mcp)
    app.add_route("/mcp", cast(Any, mcp_app), methods=["GET", "POST", "DELETE"])
    app.mount("/mcp/", mcp_app)
    return app


app = create_app()
