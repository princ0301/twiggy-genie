"""Permission checks for the reviewed disposable role provisioning setup."""

from __future__ import annotations

import os

import psycopg
import pytest

ROLE_TEST_DATABASE_URL = os.getenv("ROLE_TEST_DATABASE_URL")


@pytest.mark.skipif(not ROLE_TEST_DATABASE_URL, reason="ROLE_TEST_DATABASE_URL is not configured")
def test_runtime_role_can_read_catalogue_but_cannot_create_schema_objects() -> None:
    assert ROLE_TEST_DATABASE_URL is not None
    dsn = ROLE_TEST_DATABASE_URL.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(dsn, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SET ROLE twiggy_runtime")
            cursor.execute("SELECT count(*) FROM twiggy.restaurants")
            assert cursor.fetchone()[0] >= 0
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute("CREATE TABLE twiggy.p21_must_fail(id integer)")
            cursor.execute("RESET ROLE")
