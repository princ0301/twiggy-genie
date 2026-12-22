"""Authenticated Streamable HTTP MCP transport foundation.

P2 deliberately exposes no commerce tools.  The official SDK is mounted and
authenticated so P2 can qualify initialize and tools/list before P3 adds tools.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import HTTPException
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Receive, Scope, Send

from backend.auth import decode_token
from backend.config import Settings
from backend.db import SessionLocal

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


async def _json_error(send: Send, status_code: int, message: str) -> None:
    body = ('{"error":{"code":"UNAUTHENTICATED","message":"' + message + '"}}').encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    await send({"type": "http.response.start", "status": status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class AuthenticatedMCPApp:
    def __init__(self, app: ASGIApp, settings: Settings) -> None:
        self.app = app
        self.settings = settings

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
        db: Session = SessionLocal()
        try:
            decode_token(
                token,
                db,
                audience=self.settings.jwt_mcp_audience,
                required_scopes={"mcp"},
                settings=self.settings,
            )
        except HTTPException as exc:
            await _json_error(send, exc.status_code, str(exc.detail))
            return
        finally:
            db.close()
        inner_scope = dict(scope)
        if inner_scope.get("path") in {"/mcp", "/mcp/"}:
            inner_scope["path"] = "/"
        await self.app(inner_scope, receive, send)


def build_mcp_app(settings: Settings) -> ASGIApp:
    # The SDK performs its own DNS-rebinding checks before our principal gate.
    # Keep its host allowlist aligned with the configured browser origins while
    # retaining exact bare-host entries needed by local ASGI clients.
    hosts = {"127.0.0.1", "127.0.0.1:*", "localhost", "localhost:*", "[::1]", "[::1]:*"}
    for origin in settings.allowed_origins:
        hostname = urlsplit(origin).hostname
        if hostname:
            host = f"[{hostname}]" if ":" in hostname else hostname
            hosts.update({host, f"{host}:*"})
    security = mcp.settings.transport_security
    assert security is not None
    security.allowed_hosts = sorted(hosts)
    security.allowed_origins = list(settings.allowed_origins)
    inner = mcp.streamable_http_app()
    return AuthenticatedMCPApp(inner, settings)
