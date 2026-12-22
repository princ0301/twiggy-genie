"""Official SDK HTTP qualification against a seeded disposable PostgreSQL database."""

import os
from datetime import timedelta

import httpx
import pytest
from asgi_lifespan import LifespanManager
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from backend.api import create_app
from backend.config import Settings, get_settings
from backend.models import SCHEMA, Base
from backend.seed import ROOT, seed
from backend.test_database_guard import open_disposable_test_engine, validate_disposable_test_database

if os.getenv("CI") and not os.getenv("TEST_DATABASE_URL"):
    raise RuntimeError("CI requires TEST_DATABASE_URL for MCP transport qualification")


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL is not configured")
@pytest.mark.asyncio
async def test_official_sdk_initializes_and_lists_foundation_tools() -> None:
    assert os.getenv("TEST_DATABASE_URL") is not None
    test_url = os.environ["TEST_DATABASE_URL"]
    settings = Settings(
        app_env="test",
        database_url="postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev",
        test_database_url=test_url,
        jwt_signing_key="test-only-signing-key-with-more-than-32-chars",
        allowed_origins=["http://frontend.example.test"],
        mcp_allowed_hosts=["api.example.test", "api.example.test:*", "127.0.0.1", "127.0.0.1:*"] ,
        pgsslmode="disable",
    )
    validate_disposable_test_database(settings)
    engine = open_disposable_test_engine(test_url, settings.database_url)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)
    validate_disposable_test_database(settings)
    with engine.begin() as connection:
        Base.metadata.drop_all(connection)
        connection.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
    validate_disposable_test_database(settings)
    with engine.begin() as connection:
        connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}"))
        Base.metadata.create_all(connection)
    validate_disposable_test_database(settings)
    seed(ROOT / "1797832421911-twiggy_genie_v1.zip", factory)
    app = create_app(settings, db_engine=engine, session_factory=factory)
    app.dependency_overrides[get_settings] = lambda: settings
    try:
        transport = httpx.ASGITransport(app=app)
        async with LifespanManager(app):
            async with httpx.AsyncClient(transport=transport, base_url="http://api.example.test") as http:
                token_response = await http.post(
                    "/api/eval/token",
                    json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
                )
                assert token_response.status_code == 200
                token = token_response.json()["token"]
                http.headers["Authorization"] = f"Bearer {token}"
                http.headers["Origin"] = "http://frontend.example.test"
                async with streamable_http_client("http://api.example.test/mcp", http_client=http) as (
                    read_stream,
                    write_stream,
                    _,
                ):
                    async with ClientSession(
                        read_stream,
                        write_stream,
                        read_timeout_seconds=timedelta(seconds=10),
                    ) as session:
                        await session.initialize()
                        result = await session.list_tools()
                        assert result.tools == []
    finally:
        validate_disposable_test_database(settings)
        with engine.begin() as connection:
            Base.metadata.drop_all(connection)
            connection.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
        engine.dispose()
