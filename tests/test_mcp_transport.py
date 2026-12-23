"""Official SDK HTTP qualification against a seeded disposable PostgreSQL database."""

import asyncio
import json
import os
import socket
import subprocess
import sys
from datetime import timedelta

import httpx
import pytest
from asgi_lifespan import LifespanManager
from jsonschema import validate
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from backend.api import create_app
from backend.config import Settings, get_settings
from backend.models import SCHEMA, Base, MutationReceipt, Order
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
        mcp_allowed_hosts=["api.example.test", "api.example.test:*", "127.0.0.1", "127.0.0.1:*"],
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
                        initialized = await session.initialize()
                        assert initialized.protocolVersion
                        result = await session.list_tools()
                        names = {tool.name for tool in result.tools}
                        assert names == {
                            "search_restaurants",
                            "get_menu",
                            "add_to_cart",
                            "view_cart",
                            "preview_order",
                            "place_order",
                            "track_order",
                            "cancel_order",
                            "search_dishes",
                            "update_cart_budget",
                            "revise_cart_constraints",
                        }
                        schemas = {tool.name: tool for tool in result.tools}

                        def assert_success(name: str, response: object) -> None:
                            assert not response.isError  # type: ignore[attr-defined]
                            structured = response.structuredContent  # type: ignore[attr-defined]
                            schema = schemas[name].outputSchema
                            if schema is not None:
                                validate(structured, schema)
                            assert json.loads(response.content[0].text) == structured  # type: ignore[attr-defined]

                        restaurants = await session.call_tool("search_restaurants", {"city": "Bengaluru", "limit": 1})
                        assert_success("search_restaurants", restaurants)
                        restaurant = restaurants.structuredContent["items"][0]
                        menu = await session.call_tool("get_menu", {"restaurant_id": restaurant["id"], "limit": 1})
                        assert_success("get_menu", menu)
                        dish = menu.structuredContent["items"][0]
                        candidates = await session.call_tool(
                            "search_dishes", {"quantity": 1, "filters": {"query": dish["name"], "limit": 1}}
                        )
                        assert_success("search_dishes", candidates)
                        assert candidates.structuredContent["items"][0]["dish"]["id"] == dish["id"]
                        cart = await session.call_tool(
                            "add_to_cart", {"dish_id": dish["id"], "request_id": "mcp-add-1"}
                        )
                        assert_success("add_to_cart", cart)
                        viewed = await session.call_tool("view_cart", {})
                        assert_success("view_cart", viewed)
                        assert viewed.structuredContent == cart.structuredContent
                        budget_challenge = await session.call_tool(
                            "update_cart_budget",
                            {"expected_version": viewed.structuredContent["version"], "new_default_limit": 450},
                        )
                        assert_success("update_cart_budget", budget_challenge)
                        assert budget_challenge.structuredContent["state"] == "challenge"
                        budget_applied = await session.call_tool(
                            "update_cart_budget",
                            {
                                "expected_version": viewed.structuredContent["version"],
                                "new_default_limit": 450,
                                "ack": budget_challenge.structuredContent["ack"],
                            },
                        )
                        assert_success("update_cart_budget", budget_applied)
                        revision_challenge = await session.call_tool(
                            "revise_cart_constraints",
                            {
                                "expected_version": budget_applied.structuredContent["cart"]["version"],
                                "patch": {"max_spice": 5},
                            },
                        )
                        assert_success("revise_cart_constraints", revision_challenge)
                        revision_applied = await session.call_tool(
                            "revise_cart_constraints",
                            {
                                "expected_version": budget_applied.structuredContent["cart"]["version"],
                                "patch": {"max_spice": 5},
                                "ack": revision_challenge.structuredContent["ack"],
                            },
                        )
                        assert_success("revise_cart_constraints", revision_applied)
                        preview = await session.call_tool(
                            "preview_order", {"expected_version": revision_applied.structuredContent["cart"]["version"]}
                        )
                        assert_success("preview_order", preview)
                        confirmation = preview.structuredContent["confirmation_id"]
                        placed = await session.call_tool(
                            "place_order", {"confirmation_id": confirmation, "request_id": "mcp-place-1"}
                        )
                        assert_success("place_order", placed)
                        order_id = placed.structuredContent["order_id"]
                        tracked = await session.call_tool("track_order", {"order_id": order_id})
                        assert_success("track_order", tracked)
                        cancelled = await session.call_tool("cancel_order", {"order_id": order_id})
                        assert_success("cancel_order", cancelled)
                        unknown = await session.call_tool("view_cart", {"unexpected": True})
                        assert unknown.isError
    finally:
        validate_disposable_test_database(settings)
        with engine.begin() as connection:
            Base.metadata.drop_all(connection)
            connection.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
        engine.dispose()


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL is not configured")
@pytest.mark.asyncio
async def test_official_sdk_real_http_listener_view_cart() -> None:
    """Exercise the SDK through a real TCP listener, not only ASGITransport."""
    test_url = os.environ["TEST_DATABASE_URL"]
    settings = Settings(
        app_env="test",
        database_url="postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev",
        test_database_url=test_url,
        jwt_signing_key="test-only-signing-key-with-more-than-32-chars",
        mcp_cursor_signing_key="test-only-cursor-signing-key-with-more-than-32-chars",
        allowed_origins=["http://frontend.example.test"],
        mcp_allowed_hosts=["127.0.0.1", "127.0.0.1:*"],
        pgsslmode="disable",
    )
    validate_disposable_test_database(settings)
    engine = open_disposable_test_engine(test_url, settings.database_url)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)
    try:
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
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        child_env = os.environ.copy()
        child_env.update(
            {
                "APP_ENV": "test",
                "DATABASE_URL": test_url,
                "TEST_DATABASE_URL": test_url,
                "SEED_DATABASE_URL": test_url,
                "JWT_SIGNING_KEY": "test-only-signing-key-with-more-than-32-chars",
                "MCP_CURSOR_SIGNING_KEY": "test-only-cursor-signing-key-with-more-than-32-chars",
                "ALLOWED_ORIGINS": "http://frontend.example.test",
                "MCP_ALLOWED_HOSTS": "127.0.0.1,127.0.0.1:*",
                "PGSSLMODE": "disable",
            }
        )
        child = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "backend.api:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--log-level",
                "error",
            ],
            cwd=ROOT,
            env=child_env,
        )
        try:
            for _ in range(100):
                if child.poll() is not None:
                    raise AssertionError(f"uvicorn exited with code {child.returncode}")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                        break
                except OSError:
                    await asyncio.sleep(0.05)
            else:
                raise AssertionError("uvicorn listener did not start")
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as http:
                token_response = await http.post(
                    "/api/eval/token",
                    json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
                )
                assert token_response.status_code == 200
                http.headers.update(
                    {
                        "Authorization": f"Bearer {token_response.json()['token']}",
                        "Origin": "http://frontend.example.test",
                    }
                )
                async with streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http) as (
                    read_stream,
                    write_stream,
                    _,
                ):
                    async with ClientSession(read_stream, write_stream) as session:
                        initialized = await session.initialize()
                        assert initialized.protocolVersion
                        tools = await session.list_tools()
                        assert {tool.name for tool in tools.tools} == {
                            "search_restaurants",
                            "get_menu",
                            "add_to_cart",
                            "view_cart",
                            "preview_order",
                            "place_order",
                            "track_order",
                            "cancel_order",
                            "search_dishes",
                            "update_cart_budget",
                            "revise_cart_constraints",
                        }
                        schemas = {tool.name: tool for tool in tools.tools}

                        def assert_success(name: str, response: object) -> object:
                            assert not response.isError  # type: ignore[attr-defined]
                            structured = response.structuredContent  # type: ignore[attr-defined]
                            schema = schemas[name].outputSchema
                            if schema is not None:
                                validate(structured, schema)
                            assert json.loads(response.content[0].text) == structured  # type: ignore[attr-defined]
                            return structured

                        restaurants = assert_success(
                            "search_restaurants",
                            await session.call_tool("search_restaurants", {"city": "Bengaluru", "limit": 1}),
                        )
                        restaurant = restaurants["items"][0]  # type: ignore[index]
                        menu = assert_success(
                            "get_menu",
                            await session.call_tool("get_menu", {"restaurant_id": restaurant["id"], "limit": 1}),
                        )
                        dish = menu["items"][0]  # type: ignore[index]
                        candidates = assert_success(
                            "search_dishes",
                            await session.call_tool(
                                "search_dishes", {"quantity": 1, "filters": {"query": dish["name"], "limit": 1}}
                            ),
                        )
                        assert candidates["items"][0]["dish"]["id"] == dish["id"]  # type: ignore[index]
                        added = assert_success(
                            "add_to_cart",
                            await session.call_tool("add_to_cart", {"dish_id": dish["id"], "request_id": "tcp-add"}),
                        )
                        viewed = assert_success("view_cart", await session.call_tool("view_cart", {}))
                        assert viewed == added
                        budget = assert_success(
                            "update_cart_budget",
                            await session.call_tool(
                                "update_cart_budget",
                                {"expected_version": viewed["version"], "new_default_limit": 450},  # type: ignore[index]
                            ),
                        )
                        assert budget["state"] == "challenge"  # type: ignore[index]
                        budget_applied = assert_success(
                            "update_cart_budget",
                            await session.call_tool(
                                "update_cart_budget",
                                {
                                    "expected_version": viewed["version"],
                                    "new_default_limit": 450,
                                    "ack": budget["ack"],  # type: ignore[index]
                                },
                            ),
                        )
                        revision = assert_success(
                            "revise_cart_constraints",
                            await session.call_tool(
                                "revise_cart_constraints",
                                {
                                    "expected_version": budget_applied["cart"]["version"],  # type: ignore[index]
                                    "patch": {"max_spice": 5},
                                },
                            ),
                        )
                        revision_applied = assert_success(
                            "revise_cart_constraints",
                            await session.call_tool(
                                "revise_cart_constraints",
                                {
                                    "expected_version": budget_applied["cart"]["version"],  # type: ignore[index]
                                    "patch": {"max_spice": 5},
                                    "ack": revision["ack"],  # type: ignore[index]
                                },
                            ),
                        )
                        preview = assert_success(
                            "preview_order",
                            await session.call_tool(
                                "preview_order", {"expected_version": revision_applied["cart"]["version"]}  # type: ignore[index]
                            ),
                        )
                        placed = assert_success(
                            "place_order",
                            await session.call_tool(
                                "place_order",
                                {"confirmation_id": preview["confirmation_id"], "request_id": "tcp-place"},  # type: ignore[index]
                            ),
                        )
                        tracked = assert_success(
                            "track_order",
                            await session.call_tool("track_order", {"order_id": placed["order_id"]}),  # type: ignore[index]
                        )
                        assert tracked["order_id"] == placed["order_id"]  # type: ignore[index]
                        cancelled = assert_success(
                            "cancel_order",
                            await session.call_tool("cancel_order", {"order_id": placed["order_id"]}),  # type: ignore[index]
                        )
                        assert cancelled["status"] == "CANCELLED"  # type: ignore[index]
            with factory() as db_session:
                assert db_session.scalar(select(Order)) is not None
                assert (
                    db_session.scalar(select(MutationReceipt).where(MutationReceipt.operation == "place_order"))
                    is not None
                )
        finally:
            child.terminate()
            try:
                await asyncio.to_thread(child.wait, 10)
            except subprocess.TimeoutExpired:
                child.kill()
                await asyncio.to_thread(child.wait, 10)
    finally:
        validate_disposable_test_database(settings)
        with engine.begin() as connection:
            Base.metadata.drop_all(connection)
            connection.execute(text(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE"))
        engine.dispose()
