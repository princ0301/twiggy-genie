"""Fail-closed guard for destructive PostgreSQL integration fixtures."""

from __future__ import annotations

from urllib.parse import urlparse

from backend.config import Settings


def validate_disposable_test_database(settings: Settings) -> None:
    if settings.app_env != "test":
        raise RuntimeError("destructive database tests require APP_ENV=test")
    if not settings.test_database_url:
        raise RuntimeError("TEST_DATABASE_URL must be explicitly configured")
    parsed = urlparse(settings.test_database_url)
    if parsed.scheme not in {"postgresql", "postgresql+psycopg"}:
        raise RuntimeError("destructive tests require PostgreSQL")
    if parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("destructive tests reject remote database hosts")
    if parsed.path.removeprefix("/") != "twiggy_test":
        raise RuntimeError("destructive tests require database twiggy_test")
    if parsed.username != "twiggy_test":
        raise RuntimeError("destructive tests require dedicated twiggy_test credentials")
    if settings.database_url == settings.test_database_url:
        raise RuntimeError("TEST_DATABASE_URL must not equal DATABASE_URL")
