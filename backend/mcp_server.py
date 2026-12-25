"""Authenticated Streamable HTTP MCP transport and commerce tool mounting."""

from __future__ import annotations

import anyio
from fastapi import HTTPException
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy.orm import Session, sessionmaker
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.auth import decode_token
from backend.config import Settings
from backend.db import SessionLocal
from backend.mcp_tools import register_tools

mcp = FastMCP(
    "Twiggy Genie",
    streamable_http_path="/",
    json_response=True,
    stateless_http=True,
    transport_security=TransportSecuritySettings(
        allowed_hosts=[
            "127.0.0.1",
            "127.0.0.1:*",
            "localhost",
            "localhost:*",
            "[::1]",
            "[::1]:*",
        ],
        allowed_origins=[
            "http://127.0.0.1",
            "http://127.0.0.1:*",
            "http://localhost",
            "http://localhost:*",
            "http://[::1]",
            "http://[::1]:*",
        ],
    ),
)


def create_mcp_server() -> FastMCP:
    """Create an independent MCP server instance for an application lifespan.

    The SDK session manager is intentionally single-use.  A factory keeps test
    and embedded application instances isolated while the module-level ``mcp``
    remains available for the frozen contract inspection tools.
    """

    return FastMCP(
        "Twiggy Genie",
        streamable_http_path="/",
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[
                "127.0.0.1",
                "127.0.0.1:*",
                "localhost",
                "localhost:*",
                "[::1]",
                "[::1]:*",
            ],
            allowed_origins=[
                "http://127.0.0.1",
                "http://127.0.0.1:*",
                "http://localhost",
                "http://localhost:*",
                "http://[::1]",
                "http://[::1]:*",
            ],
        ),
    )


async def _json_error(send: Send, status_code: int, message: str) -> None:
    import json

    code = "UNAUTHENTICATED" if status_code == 401 else "FORBIDDEN"
    body = json.dumps({"error": {"code": code, "message": message, "details": {}}}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class AuthenticatedMCPApp:
    def __init__(self, app: ASGIApp, settings: Settings, session_factory: sessionmaker) -> None:
        self.app = app
        self.settings = settings
        self.session_factory = session_factory

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        origin = headers.get(b"origin")
        if origin is not None and origin.decode("latin-1") not in self.settings.allowed_origins:
            await _json_error(send, 403, "Origin is not allowed")
            return
        authorization = headers.get(b"authorization", b"").decode("latin-1")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            await _json_error(send, 401, "Authentication required")
            return
        try:
            principal = await anyio.to_thread.run_sync(self._authenticate, token)
        except HTTPException as exc:
            await _json_error(send, exc.status_code, str(exc.detail))
            return
        inner_scope = dict(scope)
        inner_scope["twiggy.principal"] = principal
        state = dict(inner_scope.get("state", {}))
        state["twiggy_principal"] = principal
        inner_scope["state"] = state
        if inner_scope.get("path") in {"/mcp", "/mcp/"}:
            inner_scope["path"] = "/"
        await self.app(inner_scope, receive, send)

    def _authenticate(self, token: str):
        db: Session = self.session_factory()
        try:
            return decode_token(
                token,
                db,
                audience=self.settings.jwt_mcp_audience,
                required_scopes={"mcp"},
                settings=self.settings,
            )
        finally:
            db.close()


def build_mcp_app(
    settings: Settings,
    *,
    session_factory: sessionmaker = SessionLocal,
    mcp_server: FastMCP | None = None,
) -> ASGIApp:
    # The SDK performs its own DNS-rebinding checks before our principal gate.
    # MCP host policy is intentionally independent from browser CORS origins.
    server = mcp_server or mcp
    hosts = list(settings.mcp_allowed_hosts)
    security = server.settings.transport_security
    assert security is not None
    security.allowed_hosts = sorted(hosts)
    security.allowed_origins = list(settings.allowed_origins)
    register_tools(server, session_factory, settings.mcp_cursor_signing_key.get_secret_value())
    inner = server.streamable_http_app()
    return AuthenticatedMCPApp(inner, settings, session_factory)
