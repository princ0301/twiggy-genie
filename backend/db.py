"""Database engine and unit-of-work helpers."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from starlette.requests import Request

from backend.config import Settings, get_settings


def build_engine(settings: Settings | None = None) -> Engine:
    settings = settings or get_settings()
    kwargs: dict[str, object] = {
        "pool_pre_ping": True,
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_max_overflow,
        "pool_timeout": settings.db_pool_timeout,
        "future": True,
    }
    if settings.database_url.startswith("postgresql"):
        connect_args: dict[str, object] = {}
        if settings.pgsslmode:
            connect_args["sslmode"] = settings.pgsslmode
        if settings.pgsslrootcert:
            connect_args["sslrootcert"] = settings.pgsslrootcert
        if connect_args:
            kwargs["connect_args"] = connect_args
    return create_engine(settings.database_url, **kwargs)


engine = build_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


def get_db(request: Request) -> Generator[Session, None, None]:
    session_factory = getattr(request.app.state, "session_factory", SessionLocal)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


def check_database(session: Session) -> None:
    session.execute(text("select 1"))
