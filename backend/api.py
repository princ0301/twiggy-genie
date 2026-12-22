"""FastAPI application for P2 foundation endpoints."""

from __future__ import annotations

import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from typing import Any, cast

from fastapi import Depends, FastAPI, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.auth import Principal, enforce_cookie_csrf, get_principal, revoke_session
from backend.config import Settings, get_settings
from backend.db import check_database, engine, get_db
from backend.mcp_server import build_mcp_app, mcp
from backend.ratelimit import SlidingWindowLimiter
from backend.schemas import (
    AddressCreate,
    AddressList,
    LoginRequest,
    ProfileInput,
    ProfilePatch,
    ProfileView,
    SignupRequest,
    TokenResponse,
)
from backend.service import (
    DomainError,
    add_address,
    authenticate_member,
    create_eval_token,
    create_member_token,
    list_addresses,
    profile_view,
    select_address,
    update_profile,
)

LOGGER = logging.getLogger("twiggy")


def _principal_dependency(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Principal:
    return get_principal(request, db, audience=settings.jwt_audience, settings=settings)


def _request_id(request: Request) -> str:
    return request.headers.get("X-Request-ID") or str(uuid.uuid4())


def _set_session_cookies(response: Response, token: str, settings: Settings) -> None:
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
        settings.csrf_cookie_name,
        csrf,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        max_age=settings.access_token_minutes * 60,
        path="/",
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    eval_limiter = SlidingWindowLimiter(settings.eval_rate_limit_per_minute)
    global_eval_limiter = SlidingWindowLimiter(settings.eval_global_rate_limit_per_minute)
    auth_limiter = SlidingWindowLimiter(settings.auth_rate_limit_per_minute)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        LOGGER.info("twiggy_startup", extra={"environment": settings.app_env})
        async with mcp.session_manager.run():
            yield
        engine.dispose()

    app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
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
        except Exception:
            LOGGER.exception("unhandled_request", extra={"request_id": request_id})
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

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "INVALID_INPUT",
                    "message": "Request validation failed.",
                    "details": {"fields": exc.errors()},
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
        if not auth_limiter.allow(request.client.host if request.client else "unknown"):
            return JSONResponse(
                status_code=429,
                content={"error": {"code": "RATE_LIMITED", "message": "Try again later."}},
            )
        token = create_member_token(db, payload.profile, str(payload.email), payload.password, settings)
        _set_session_cookies(response, token, settings)
        return TokenResponse(token=token)

    @app.post("/api/auth/login", response_model=TokenResponse)
    def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
        if not auth_limiter.allow(request.client.host if request.client else "unknown"):
            return JSONResponse(
                status_code=429,
                content={"error": {"code": "RATE_LIMITED", "message": "Try again later."}},
            )
        token = authenticate_member(db, str(payload.email), payload.password, settings)
        _set_session_cookies(response, token, settings)
        return TokenResponse(token=token)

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
        response.delete_cookie(settings.session_cookie_name, path="/")
        response.delete_cookie(settings.csrf_cookie_name, path="/")
        return response

    @app.post("/api/eval/token", response_model=TokenResponse)
    def eval_token(payload: ProfileInput, request: Request, response: Response, db: Session = Depends(get_db)):
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > settings.eval_max_body_bytes:
            return JSONResponse(
                status_code=413,
                content={"error": {"code": "BODY_TOO_LARGE", "message": "Request is too large."}},
            )
        key = request.client.host if request.client else "unknown"
        if not eval_limiter.allow(key) or not global_eval_limiter.allow("global"):
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": "60"},
                content={"error": {"code": "RATE_LIMITED", "message": "Try again later."}},
            )
        token = create_eval_token(db, payload, settings)
        response.headers["Cache-Control"] = "no-store"
        return TokenResponse(token=token)

    @app.get("/api/profile", response_model=ProfileView)
    def get_profile(principal: Principal = Depends(_principal_dependency), db: Session = Depends(get_db)):
        return profile_view(db, principal.user_id)

    @app.patch("/api/profile", response_model=ProfileView)
    def patch_profile(
        payload: ProfilePatch,
        request: Request,
        principal: Principal = Depends(_principal_dependency),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return update_profile(db, principal.user_id, payload)

    @app.post("/api/addresses", response_model=dict, status_code=status.HTTP_201_CREATED)
    def post_address(
        payload: AddressCreate,
        request: Request,
        principal: Principal = Depends(_principal_dependency),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return add_address(db, principal.user_id, payload)

    @app.get("/api/addresses", response_model=AddressList)
    def get_addresses(principal: Principal = Depends(_principal_dependency), db: Session = Depends(get_db)):
        return {"items": list_addresses(db, principal.user_id)}

    @app.put("/api/profile/address", response_model=ProfileView)
    def put_address(
        address_id: uuid.UUID,
        expected_version: int,
        request: Request,
        principal: Principal = Depends(_principal_dependency),
        db: Session = Depends(get_db),
    ):
        enforce_cookie_csrf(request, principal, settings)
        return select_address(db, principal.user_id, address_id, expected_version)

    mcp_app = build_mcp_app(settings)
    app.add_route("/mcp", cast(Any, mcp_app), methods=["GET", "POST", "DELETE"])
    app.mount("/mcp/", mcp_app)
    return app


app = create_app()
