from fastapi.testclient import TestClient

from backend.api import _address_required_guidance, app
from backend.genie_agent import ToolFailure


def test_liveness_does_not_require_database() -> None:
    response = TestClient(app).get("/health/live")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_mcp_paths_are_canonical_and_require_bearer_auth() -> None:
    client = TestClient(app)
    for path in ("/mcp", "/mcp/"):
        response = client.post(path, follow_redirects=False)
        assert response.status_code == 401
        assert response.history == []
        assert response.json() == {
            "error": {"code": "UNAUTHENTICATED", "message": "Authentication required", "details": {}}
        }


def test_invalid_eval_profile_is_rejected_before_database_allocation() -> None:
    response = TestClient(app).post(
        "/api/eval/token",
        json={"diet": "invalid", "allergens": [], "city": "Bengaluru", "budget": 500},
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_INPUT"


def test_address_required_tool_failure_has_profile_guidance_even_when_grouped() -> None:
    failure = ExceptionGroup("MCP task failed", [ToolFailure("ADDRESS_REQUIRED", "address needed", {})])

    assert _address_required_guidance(failure) == (
        "Please add an active delivery address in Profile before searching dishes, then retry."
    )
    assert _address_required_guidance(ToolFailure("DIET_BLOCKED", "blocked", {})) is None
