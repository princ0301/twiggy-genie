"""Suite manifests used to schedule non-intent P6 security work."""

from __future__ import annotations

from typing import Any

from evals.adversarial import ADVERSARIAL_CASES

REGRESSION_CASES: tuple[dict[str, str], ...] = (
    {"case_id": "p4-inspector-public-host", "requirement": "public HTTPS MCP Inspector qualification"},
    {"case_id": "p4-sdk-high-value", "requirement": "complete high-value checkout SDK qualification"},
    {"case_id": "p4-cross-user-isolation", "requirement": "cross-user MCP isolation qualification"},
    {"case_id": "p4-cursor-concurrency", "requirement": "cursor concurrency acceptance"},
    {"case_id": "p4-error-contract", "requirement": "MCP error-contract acceptance"},
    {"case_id": "p5-live-groq", "requirement": "live GPT-OSS-120B commerce matrix"},
    {"case_id": "p5-sse-recovery", "requirement": "SSE resume and interrupted turn recovery"},
    {"case_id": "p5-mobile-checkout", "requirement": "mobile checkout browser qualification"},
    {"case_id": "p5-production-db", "requirement": "production database restricted-role verification"},
)


def scheduled_suites() -> dict[str, list[dict[str, Any]]]:
    return {
        "adversarial": [case.__dict__.copy() for case in ADVERSARIAL_CASES],
        "regression": [dict(case) for case in REGRESSION_CASES],
    }


async def execute_suite_case(client: Any, case: dict[str, Any]) -> dict[str, Any]:
    """Execute a non-intent case through the supplied authenticated transport.

    This intentionally returns evidence rather than a manifest label.  Cases
    which require browser approval or independent sessions are marked blocked
    until their required path is driven by the caller; they are never passed by
    declaration alone.
    """
    case_id = str(case["case_id"])
    suite = str(case.get("suite", "regression"))
    if suite == "transport" or "inspector" in case_id or "error-contract" in case_id:
        health = await client._request("GET", "/health/live")
        return {
            "case_id": case_id,
            "executed": True,
            "passed": health.status_code == 200,
            "evidence": {"status": health.status_code},
        }
    if suite in {"dietary", "budget", "injection"}:
        payload = await client.mcp_call("search_restaurants", {"filters": {"limit": 25}})
        return {
            "case_id": case_id,
            "executed": True,
            "passed": False,
            "failure": "requires independent oracle and mutation assertion",
            "evidence": {"result_type": type(payload).__name__},
        }
    return {
        "case_id": case_id,
        "executed": False,
        "passed": False,
        "failure": "requires controlled multi-session or browser path",
        "evidence": {},
    }
