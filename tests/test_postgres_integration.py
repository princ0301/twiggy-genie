"""PostgreSQL-only tests. They are skipped when no isolated test DSN is set."""

import os

import pytest
from sqlalchemy import inspect, text

from backend.config import Settings
from backend.models import SCHEMA, Base
from backend.test_database_guard import open_disposable_test_engine, validate_disposable_test_database

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
if os.getenv("CI") and not TEST_DATABASE_URL:
    raise RuntimeError("CI requires TEST_DATABASE_URL; refusing an unexpectedly skipped PostgreSQL suite")


@pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not configured")
def test_postgres_schema_is_available() -> None:
    assert TEST_DATABASE_URL is not None
    settings = Settings(
        app_env="test",
        database_url="postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev",
        test_database_url=TEST_DATABASE_URL,
    )
    validate_disposable_test_database(settings)
    engine = open_disposable_test_engine(TEST_DATABASE_URL, settings.database_url)
    validate_disposable_test_database(settings)
    with engine.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        Base.metadata.create_all(connection)
    try:
        tables = set(inspect(engine).get_table_names(schema=SCHEMA))
        assert {"users", "profiles", "addresses", "restaurants", "dishes", "carts"} <= tables
    finally:
        validate_disposable_test_database(settings)
        Base.metadata.drop_all(engine)
        validate_disposable_test_database(settings)
        with engine.begin() as connection:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
        engine.dispose()
