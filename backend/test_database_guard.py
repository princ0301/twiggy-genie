"""Fail-closed guard for destructive PostgreSQL integration fixtures."""

from __future__ import annotations

from urllib.parse import urlparse

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine

from backend.config import Settings


def validate_disposable_test_database_url(test_database_url: str, database_url: str) -> None:
    """Validate a destructive target without opening a database connection."""
    _validate_values("test", test_database_url, database_url)


def validate_disposable_test_database(settings: Settings) -> None:
    _validate_values(settings.app_env, settings.test_database_url, settings.database_url)


def _validate_values(app_env: str, test_database_url: str | None, database_url: str) -> None:
    if app_env != "test":
        raise RuntimeError("destructive database tests require APP_ENV=test")
    if not test_database_url:
        raise RuntimeError("TEST_DATABASE_URL must be explicitly configured")
    parsed = urlparse(test_database_url)
    # libpq accepts query parameters that can override the authority/path
    # supplied in a PostgreSQL URI (for example host, port, user or dbname).
    # Reject the entire query component for destructive targets so validation
    # cannot bless one identity while the driver connects as another.
    if parsed.query:
        raise RuntimeError("destructive tests reject DSN query parameters")
    if parsed.fragment:
        raise RuntimeError("destructive tests reject DSN fragments")
    if parsed.scheme not in {"postgresql", "postgresql+psycopg"}:
        raise RuntimeError("destructive tests require PostgreSQL")
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("destructive tests reject remote database hosts")
    if parsed.path.removeprefix("/") != "twiggy_test":
        raise RuntimeError("destructive tests require database twiggy_test")
    if parsed.username != "twiggy_test":
        raise RuntimeError("destructive tests require dedicated twiggy_test credentials")
    development = urlparse(database_url)
    if development.query:
        raise RuntimeError("DATABASE_URL contains connection identity overrides")
    if (
        development.hostname == parsed.hostname
        and development.port == parsed.port
        and development.path == parsed.path
    ):
        raise RuntimeError("TEST_DATABASE_URL must not equal DATABASE_URL")


def open_disposable_test_engine(test_database_url: str, database_url: str) -> Engine:
    """Guard before opening the first connection to a destructive test target."""
    validate_disposable_test_database_url(test_database_url, database_url)
    return create_engine(test_database_url, pool_pre_ping=True)
