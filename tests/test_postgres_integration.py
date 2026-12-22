"""PostgreSQL-only tests. They are skipped when no isolated test DSN is set."""

import os

import pytest
from sqlalchemy import create_engine, inspect, text

from backend.models import SCHEMA, Base

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")


@pytest.mark.skipif(not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not configured")
def test_postgres_schema_is_available() -> None:
    assert TEST_DATABASE_URL is not None
    if not TEST_DATABASE_URL.endswith("/twiggy_test"):
        pytest.skip("destructive integration fixture requires a database named twiggy_test")
    engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True)
    with engine.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        Base.metadata.create_all(connection)
    try:
        tables = set(inspect(engine).get_table_names(schema=SCHEMA))
        assert {"users", "profiles", "addresses", "restaurants", "dishes", "carts"} <= tables
    finally:
        Base.metadata.drop_all(engine)
        with engine.begin() as connection:
            connection.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
        engine.dispose()
