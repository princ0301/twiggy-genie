"""Official SDK HTTP qualification against a seeded disposable PostgreSQL database."""

import os
from datetime import timedelta

import httpx
import pytest
from asgi_lifespan import LifespanManager
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client

from backend.api import app


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL is not configured")
@pytest.mark.asyncio
async def test_official_sdk_initializes_and_lists_foundation_tools() -> None:
    transport = httpx.ASGITransport(app=app)
    async with LifespanManager(app):
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as http:
            token_response = await http.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
            )
            assert token_response.status_code == 200
            token = token_response.json()["token"]
            http.headers["Authorization"] = f"Bearer {token}"
            async with streamable_http_client("http://127.0.0.1/mcp", http_client=http) as (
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
