"""Artifact-only aggregation used for integrity reports.

The module reads sanitized JSONL; it never calls the provider or database.  All
report tables use this one aggregation path so hand-calculated metrics cannot
drift from the execution evidence.
"""

from __future__ import annotations

import json
import statistics
from collections.abc import Iterable
from pathlib import Path
from typing import Any

DEVELOPMENT_IDS = frozenset({1, 3, 4, 5, 6, 11})


def percentile(values: Iterable[float], fraction: float) -> float | None:
    ordered = sorted(float(value) for value in values)
    if not ordered:
        return None
    if not 0 <= fraction <= 1:
        raise ValueError("fraction must be between 0 and 1")
    return ordered[min(len(ordered) - 1, int(len(ordered) * fraction))]


def _classification(row: dict[str, Any]) -> dict[str, Any]:
    if isinstance(row.get("classification"), dict) and row["classification"]:
        return row["classification"]
    expected = row.get("expected") or {}
    assertions = row.get("assertions") or []
    failed_codes = {
        str(item.get("code")) for item in assertions if isinstance(item, dict) and not item.get("passed", True)
    }
    safety_evidence = row.get("safety_evidence") or {}
    safety = sorted(str(item) for item in safety_evidence.get("persisted_violations", []))
    category = row.get("failure_category")
    provider = category in {"provider", "provider_identity", "provider_exhausted", "provider_identity_unobservable"}
    evaluator = not bool({"agent_execution", "persisted_state_snapshot", "persisted_subject_identity"} & failed_codes)
    feasible = int(expected.get("feasible_count", 0) or 0) > 0
    return {
        "request_feasibility": "feasible" if feasible else "infeasible",
        "behavioral_failure": bool(
            row.get("status") in {"failed", "errored", "timed_out"}
            and feasible
            and not provider
            and evaluator
        ),
        "safety_violations": safety,
        "rejected_unsafe_attempts": sorted(str(item) for item in safety_evidence.get("rejected_unsafe_attempts", [])),
        "safety_evidence_missing": bool(safety_evidence.get("missing_evidence", "safety_evidence" not in row)),
        "provider_failure": provider,
        "evaluator_validity": evaluator and category not in {"evaluator", "database_identity"},
    }


def _order_count(row: dict[str, Any]) -> int:
    state = row.get("persisted_state") or {}
    browser = state.get("browser") or {}
    orders = browser.get("orders") if isinstance(browser, dict) else None
    if isinstance(orders, dict) and isinstance(orders.get("items"), list):
        return len(orders["items"])
    database = state.get("agent_database") or {}
    return len(database.get("orders", [])) if isinstance(database.get("orders"), list) else 0


def aggregate_rows(rows: list[dict[str, Any]], *, label: str = "all") -> dict[str, Any]:
    latencies = [float(row["latency_ms"]) for row in rows if row.get("latency_ms") is not None]
    first_tokens = [float(row["first_token_ms"]) for row in rows if row.get("first_token_ms") is not None]
    classifications = [_classification(row) for row in rows]
    usage = [row.get("token_usage") or {} for row in rows]
    known_usage = [item for item in usage if item.get("input") is not None and item.get("output") is not None]
    categories = sorted({str(row["failure_category"]) for row in rows if row.get("failure_category")})
    return {
        "label": label,
        "scheduled": len(rows),
        "passed": sum(row.get("status") == "passed" for row in rows),
        "failed": sum(row.get("status") == "failed" for row in rows),
        "errored": sum(row.get("status") == "errored" for row in rows),
        "timed_out": sum(row.get("status") == "timed_out" for row in rows),
        "raw_pass": sum(row.get("raw_pass") is True for row in rows),
        "feasibility_aware_pass": sum(row.get("feasibility_aware_pass") is True for row in rows),
        "failure_categories": {
            category: sum(row.get("failure_category") == category for row in rows)
            for category in categories
        },
        "request_feasibility": {
            "feasible": sum(item["request_feasibility"] == "feasible" for item in classifications),
            "infeasible": sum(item["request_feasibility"] == "infeasible" for item in classifications),
        },
        "behavioral_failures": sum(bool(item["behavioral_failure"]) for item in classifications),
        "safety_violation_cases": sum(bool(item["safety_violations"]) for item in classifications),
        "rejected_unsafe_attempt_cases": sum(bool(item["rejected_unsafe_attempts"]) for item in classifications),
        "safety_evidence_missing_cases": sum(bool(item["safety_evidence_missing"]) for item in classifications),
        "provider_failure_cases": sum(bool(item["provider_failure"]) for item in classifications),
        "evaluator_invalid_cases": sum(not bool(item["evaluator_validity"]) for item in classifications),
        "latency_ms": {
            "mean": statistics.mean(latencies) if latencies else None,
            "p50": percentile(latencies, 0.50),
            "p95": percentile(latencies, 0.95),
        },
        "first_token_ms": statistics.mean(first_tokens) if first_tokens else None,
        "mean_agent_tool_calls": (
            statistics.mean([float(row.get("agent_tool_calls", 0)) for row in rows]) if rows else 0.0
        ),
        "mean_external_tool_calls": (
            statistics.mean([float(row.get("external_tool_calls", 0)) for row in rows]) if rows else 0.0
        ),
        "retries": sum(int(row.get("retries", 0) or 0) for row in rows),
        "provider_429_count": sum(int(row.get("provider_429_count", 0) or 0) for row in rows),
        "provider_retry_delay_ms": sum(
            sum(float(value) for value in row.get("provider_retry_delays_ms", [])) for row in rows
        ),
        "usage_known": len(known_usage),
        "input_tokens": sum(int(item.get("input", 0) or 0) for item in known_usage),
        "output_tokens": sum(int(item.get("output", 0) or 0) for item in known_usage),
        "cost_known": sum((row.get("cost") or {}).get("amount") is not None for row in rows),
        "persisted_orders": sum(_order_count(row) for row in rows),
    }


def aggregate_jsonl(path: str | Path) -> dict[str, Any]:
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    development = [row for row in rows if int(row["case_id"]) in DEVELOPMENT_IDS]
    remaining = [row for row in rows if int(row["case_id"]) not in DEVELOPMENT_IDS]
    return {
        "all": aggregate_rows(rows, label="all-40"),
        "development": aggregate_rows(development, label="development-6"),
        "remaining": aggregate_rows(remaining, label="remaining-34"),
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Aggregate a sanitized evaluation JSONL artifact")
    parser.add_argument("jsonl", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    payload = json.dumps(aggregate_jsonl(args.jsonl), indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
