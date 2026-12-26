"""Custom JWT and Argon2id authentication.

Supabase Auth is intentionally not used.  JWTs are issued only after a user and
its session row have committed, and every authenticated request checks the
session revocation record.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher, Type
from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import Settings, get_settings
from backend.models import AuthSession, User

PASSWORDS = PasswordHasher(type=Type.ID)


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    session_id: uuid.UUID
    jti: str
    channel: str
    scopes: frozenset[str]
    auth_method: str

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes


def hash_password(password: str) -> str:
    if len(password) < 10:
        raise ValueError("password must contain at least 10 characters")
    return PASSWORDS.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return PASSWORDS.verify(password_hash, password)
    except Exception:
        return False


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def create_session_record(
    db: Session,
    user: User,
    *,
    channel: str,
    scopes: set[str],
    lifetime_minutes: int,
    parent_session_id: uuid.UUID | None = None,
    max_expires_at: datetime | None = None,
    execution_thread_id: uuid.UUID | None = None,
    execution_generation: uuid.UUID | None = None,
    settings: Settings | None = None,
) -> tuple[AuthSession, str]:
    settings = settings or get_settings()
    now = datetime.now(UTC)
    expires = now + timedelta(minutes=lifetime_minutes)
    if max_expires_at is not None:
        expires = min(expires, max_expires_at)
    if expires <= now:
        raise ValueError("session expiry must be in the future")
    jti = secrets.token_urlsafe(32)
    record = AuthSession(
        user_id=user.id,
        parent_session_id=parent_session_id,
        execution_thread_id=execution_thread_id,
        execution_generation=execution_generation,
        jti_digest=_digest(jti),
        channel=channel,
        audience=(settings.jwt_mcp_audience if channel in {"eval", "external", "genie"} else settings.jwt_audience),
        scopes=" ".join(sorted(scopes)),
        created_at=now,
        expires_at=expires,
    )
    db.add(record)
    db.flush()
    audience: str = record.audience
    claims: dict[str, Any] = {
        "iss": settings.jwt_issuer,
        "aud": audience,
        "sub": str(user.id),
        "sid": str(record.id),
        "jti": jti,
        "iat": now,
        "exp": expires,
        "scope": " ".join(sorted(scopes)),
        "channel": channel,
    }
    token = jwt.encode(
        claims,
        settings.jwt_signing_key.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )
    return record, token


def decode_token(
    token: str,
    db: Session,
    *,
    audience: str,
    required_scopes: set[str] | None = None,
    settings: Settings | None = None,
) -> Principal:
    settings = settings or get_settings()
    try:
        claims = jwt.decode(
            token,
            settings.jwt_signing_key.get_secret_value(),
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            audience=audience,
            options={"require": ["iss", "aud", "sub", "sid", "jti", "iat", "exp", "scope"]},
        )
        user_id = uuid.UUID(str(claims["sub"]))
        session_id = uuid.UUID(str(claims["sid"]))
    except (jwt.PyJWTError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials") from exc

    scopes = frozenset(str(claims["scope"]).split())
    channel = str(claims.get("channel", ""))
    if required_scopes and not required_scopes.issubset(scopes):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient scope")
    record = db.scalar(
        select(AuthSession).where(
            AuthSession.id == session_id,
            AuthSession.user_id == user_id,
            AuthSession.jti_digest == _digest(str(claims["jti"])),
        )
    )
    now = datetime.now(UTC)
    parent = None
    if record is not None and record.parent_session_id is not None:
        parent = db.scalar(
            select(AuthSession).where(
                AuthSession.id == record.parent_session_id,
                AuthSession.user_id == user_id,
            )
        )
    user = db.get(User, user_id)
    if (
        record is None
        or record.revoked_at is not None
        or record.expires_at <= now
        or user is None
        or user.disabled_at is not None
        or record.channel != channel
        or frozenset(record.scopes.split()) != scopes
        or record.audience != audience
        or (
            record.parent_session_id is not None
            and (
                parent is None
                or parent.revoked_at is not None
                or parent.expires_at <= now
            )
        )
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    return Principal(
        user_id=user_id,
        session_id=session_id,
        jti=str(claims["jti"]),
        channel=channel,
        scopes=scopes,
        auth_method="bearer",
    )


def _bearer(request: Request) -> str | None:
    value = request.headers.get("Authorization")
    if not value:
        return None
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    return token


def get_principal(
    request: Request,
    db: Session,
    *,
    audience: str | None = None,
    required_scopes: set[str] | None = None,
    settings: Settings | None = None,
) -> Principal:
    settings = settings or get_settings()
    token = _bearer(request)
    auth_method = "bearer"
    if token is None:
        token = request.cookies.get(settings.session_cookie_name)
        auth_method = "cookie"
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    principal = decode_token(
        token,
        db,
        audience=audience or settings.jwt_audience,
        required_scopes=required_scopes,
        settings=settings,
    )
    return Principal(
        user_id=principal.user_id,
        session_id=principal.session_id,
        jti=principal.jti,
        channel=principal.channel,
        scopes=principal.scopes,
        auth_method=auth_method,
    )


def get_refresh_principal(request: Request, db: Session, settings: Settings | None = None) -> Principal:
    settings = settings or get_settings()
    token = request.cookies.get(settings.refresh_cookie_name)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    principal = decode_token(
        token,
        db,
        audience=settings.jwt_audience,
        required_scopes={"refresh"},
        settings=settings,
    )
    if principal.channel != "refresh":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
    return Principal(
        user_id=principal.user_id,
        session_id=principal.session_id,
        jti=principal.jti,
        channel=principal.channel,
        scopes=principal.scopes,
        auth_method="cookie",
    )


def enforce_cookie_csrf(request: Request, principal: Principal, settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    if principal.auth_method != "cookie":
        return
    cookie = request.cookies.get(settings.csrf_cookie_name)
    header = request.headers.get(settings.csrf_header_name)
    if not cookie or not header or not secrets.compare_digest(cookie, header):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF validation failed")


def revoke_session(db: Session, principal: Principal) -> None:
    records: list[AuthSession] = []
    frontier = {principal.session_id}
    while frontier:
        batch = db.scalars(
            select(AuthSession).where(
                AuthSession.user_id == principal.user_id,
                (AuthSession.id.in_(frontier) if len(frontier) > 1 else AuthSession.id == next(iter(frontier))),
            ).with_for_update()
        ).all()
        records.extend(batch)
        children = db.scalars(
            select(AuthSession.id).where(
                AuthSession.user_id == principal.user_id,
                AuthSession.parent_session_id.in_(frontier),
            ).with_for_update()
        ).all()
        frontier = set(children) - {record.id for record in records}
    now = datetime.now(UTC)
    for record in records:
        record.revoked_at = now
