"""Offline contract checks for the P4 MCP adapter."""

import asyncio
import json

import pytest
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

import backend.api  # noqa: F401 - create_app registers the production tools
from backend.mcp_server import mcp
from backend.mcp_tools import _register, _tool_error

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

    assert list(tools["search_restaurants"].parameters["properties"]) == ["filters"]
    assert "restaurant_id" in tools["get_menu"].parameters["properties"]
    assert "ack" in tools["update_cart_budget"].parameters["properties"]
    assert "ack" in tools["revise_cart_constraints"].parameters["properties"]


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
