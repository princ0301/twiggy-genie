"""Offline contract checks for the P4 MCP adapter."""

import asyncio
import json
import uuid
from pathlib import Path

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from sqlalchemy.orm import sessionmaker

import backend.api  # noqa: F401 - create_app registers the production tools
from backend.auth import Principal
from backend.mcp_server import mcp
from backend.mcp_tools import _cursor, _decode_cursor, _register, _run, _tool_error, configure

EXPECTED_TOOLS = {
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


def test_p4_tool_discovery_is_frozen_and_strict() -> None:
    tools = {tool.name: tool for tool in mcp._tool_manager.list_tools()}
    assert set(tools) == EXPECTED_TOOLS
    for tool in tools.values():
        assert tool.parameters.get("additionalProperties") is False
        assert tool.parameters["type"] == "object"

    fixture_path = Path(__file__).parent / "fixtures" / "p4_mcp_contract.json"
    expected = json.loads(fixture_path.read_text(encoding="utf-8"))
    for name, properties in expected.items():
        assert list(tools[name].parameters["properties"]) == properties
    assert "filters" not in tools["search_restaurants"].parameters["properties"]
    restaurant_output = tools["search_restaurants"].fn_metadata.output_schema
    assert restaurant_output is not None
    assert "description" not in json.dumps(restaurant_output)


def test_business_tool_error_is_json_without_sdk_prefix() -> None:
    server = FastMCP("contract-test")

    def fail() -> dict[str, str]:
        raise _tool_error("NOT_FOUND", "No such order.", {"owner": "current-user"})

    _register(server, name="failure", description="test", fn=fail)
    tool = server._tool_manager.get_tool("failure")
    assert tool is not None

    async def invoke() -> str:
        with pytest.raises(ToolError) as exc:
            await tool.run({}, convert_result=False)
        return str(exc.value)

    payload = json.loads(asyncio.run(invoke()))
    assert payload == {
        "error": {"code": "NOT_FOUND", "message": "No such order.", "details": {"owner": "current-user"}}
    }


def test_unexpected_service_exception_is_sanitized() -> None:
    with pytest.raises(ToolError) as exc:
        _run(lambda _db: 1 / 0)
    assert json.loads(str(exc.value)) == {
        "error": {"code": "INTERNAL_ERROR", "message": "The request could not be completed.", "details": {}}
    }


def test_unexpected_sdk_exception_is_sanitized_without_sentinel() -> None:
    server = FastMCP("unexpected-test")

    def fail() -> dict[str, str]:
        raise RuntimeError("sensitive sentinel should never reach the client")

    _register(server, name="unexpected", description="test", fn=fail)
    tool = server._tool_manager.get_tool("unexpected")
    assert tool is not None

    async def invoke() -> str:
        with pytest.raises(ToolError) as exc:
            await tool.run({}, convert_result=False)
        return str(exc.value)

    message = asyncio.run(invoke())
    assert "sensitive sentinel" not in message
    assert json.loads(message) == {
        "error": {"code": "INTERNAL_ERROR", "message": "The request could not be completed.", "details": {}}
    }


def test_search_cursor_is_keyset_bound_and_tamper_evident() -> None:
    configure(sessionmaker(), "a" * 48)
    principal = Principal(
        user_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        jti="jti",
        channel="external",
        scopes=frozenset({"mcp"}),
        auth_method="bearer",
    )
    payload = {
        "next_sort_key": [1, -4.5, 20, 200, "D0001"],
        "cart_version": 3,
        "profile_version": 2,
        "catalogue_revision": "b" * 64,
        "address_revision": "address:1",
    }
    token = _cursor(payload, principal, query='{"limit":25}', quantity=2, replacement="D0002")
    assert token is not None
    decoded = _decode_cursor(
        token,
        principal,
        query='{"limit":25}',
        quantity=2,
        replacement="D0002",
        cart_version=3,
    )
    assert decoded is not None and decoded["a"][-1] == "D0001"
    with pytest.raises(ToolError):
        _decode_cursor(
            token[:-1] + ("A" if token[-1] != "A" else "B"),
            principal,
            query='{"limit":25}',
            quantity=2,
            replacement="D0002",
            cart_version=3,
        )
    with pytest.raises(ToolError):
        _decode_cursor(
            token,
            principal,
            query='{"limit":25}',
            quantity=1,
            replacement="D0002",
            cart_version=3,
        )
    foreign = Principal(
        user_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        jti="foreign",
        channel="external",
        scopes=frozenset({"mcp"}),
        auth_method="bearer",
    )
    with pytest.raises(ToolError):
        _decode_cursor(
            token,
            foreign,
            query='{"limit":25}',
            quantity=2,
            replacement="D0002",
            cart_version=3,
        )
