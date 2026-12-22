"""Permission checks for the reviewed disposable role provisioning setup."""

from __future__ import annotations

import os

import psycopg
import pytest

from backend.config import Settings
from backend.test_database_guard import validate_disposable_test_database

ROLE_TEST_DATABASE_URL = os.getenv("ROLE_TEST_DATABASE_URL")


@pytest.mark.skipif(not ROLE_TEST_DATABASE_URL, reason="ROLE_TEST_DATABASE_URL is not configured")
def test_runtime_role_can_read_catalogue_but_catalogue_is_read_only() -> None:
    assert ROLE_TEST_DATABASE_URL is not None
    settings = Settings(
        app_env="test",
        database_url="postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev",
        test_database_url=ROLE_TEST_DATABASE_URL,
    )
    validate_disposable_test_database(settings)
    dsn = ROLE_TEST_DATABASE_URL.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(dsn, autocommit=True) as connection:
        with connection.cursor() as cursor:
            cursor.execute("SET ROLE twiggy_runtime")
            cursor.execute("SELECT count(*) FROM twiggy.restaurants")
            assert cursor.fetchone()[0] >= 0
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute(
                    "INSERT INTO twiggy.restaurants "
                    "(id,name,city,cuisine,description,lat,lng,rating,open_hours,is_open,price_band) "
                    "VALUES ('R999','p21','Bengaluru','test','test',0,0,0,'00:00-00:00',false,1)"
                )
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cursor.execute("CREATE TABLE twiggy.p21_must_fail(id integer)")
            cursor.execute("RESET ROLE")
