"""Sanitized traces, manifests and denominator-preserving result files."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SENSITIVE_KEYS = {
    "authorization",
    "token",
    "password",
    "secret",
    "confirmation_id",
    "ack",
    "high_value_ack",
    "action_nonce",
    "nonce",
    "jti",
    "session_id",
    "email",
    "csrf",
    "cookie",
}


def sanitize(value: Any, *, key: str = "") -> Any:
    if key.lower() in SENSITIVE_KEYS:
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): sanitize(v, key=str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize(item) for item in value]
    if isinstance(value, str) and ("bearer " in value.lower() or len(value) > 512):
        return "[REDACTED]"
    return value


def _git_revision() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, stderr=subprocess.DEVNULL).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


@dataclass
class Trace:
    events: list[dict[str, Any]] = field(default_factory=list)

    def add(self, kind: str, **payload: Any) -> None:
        self.events.append({"at": datetime.now(UTC).isoformat(), "kind": kind, **sanitize(payload)})


@dataclass
class CaseResult:
    case_id: int
    text: str
    profile: dict[str, Any]
    expected: dict[str, Any]
    status: str = "errored"
    assertions: list[dict[str, Any]] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)
    failure_category: str | None = None
    tool_calls: int = 0
    agent_tool_calls: int = 0
    external_tool_calls: int = 0
    retries: int = 0
    provider_429_count: int = 0
    provider_retry_delays_ms: list[float] = field(default_factory=list)
    provider_evidence: dict[str, Any] = field(default_factory=dict)
    # Schema repairs and network retries are separate causes of extra requests.
    provider_requests: dict[str, int] = field(default_factory=dict)
    safety_evidence: dict[str, Any] = field(default_factory=dict)
    latency_ms: float | None = None
    first_token_ms: float | None = None
    token_usage: dict[str, int | None] = field(
        default_factory=lambda: {"input": None, "output": None, "cached": None, "other": None}
    )
    cost: dict[str, Any] = field(default_factory=lambda: {"currency": "INR", "amount": None, "basis": "unknown"})
    trace: list[dict[str, Any]] = field(default_factory=list)
    persisted_state: dict[str, Any] = field(default_factory=dict)
    subject_fingerprint: str | None = None
    raw_pass: bool | None = None
    feasibility_aware_pass: bool | None = None
    classification: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return sanitize(
            {
                "case_id": self.case_id,
                "text": self.text,
                "profile": self.profile,
                "expected": self.expected,
                "status": self.status,
                "assertions": self.assertions,
                "failures": self.failures,
                "failure_category": self.failure_category,
                "tool_calls": self.tool_calls,
                "agent_tool_calls": self.agent_tool_calls,
                "external_tool_calls": self.external_tool_calls,
                "retries": self.retries,
                "provider_429_count": self.provider_429_count,
                "provider_retry_delays_ms": self.provider_retry_delays_ms,
                "provider_evidence": self.provider_evidence,
                "provider_requests": self.provider_requests,
                "safety_evidence": self.safety_evidence,
                "latency_ms": self.latency_ms,
                "first_token_ms": self.first_token_ms,
                "token_usage": self.token_usage,
                "cost": self.cost,
                "trace": self.trace,
                "persisted_state": self.persisted_state,
                "subject_fingerprint": self.subject_fingerprint,
                "raw_pass": self.raw_pass,
                "feasibility_aware_pass": self.feasibility_aware_pass,
                "classification": self.classification,
            }
        )


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:16]


def classify_case(result: CaseResult) -> dict[str, Any]:
    """Return orthogonal dimensions; one category must not hide another."""

    expected_feasible = int(result.expected.get("feasible_count", 0) or 0) > 0
    failed_codes = {
        str(item.get("code"))
        for item in result.assertions
        if isinstance(item, dict) and not item.get("passed", True)
    }
    safety = result.safety_evidence or {}
    safety_codes = sorted(str(item) for item in safety.get("persisted_violations", []))
    provider_failure = result.failure_category in {
        "provider",
        "provider_identity",
        "provider_identity_unobservable",
        "provider_exhausted",
    } or any(
        event.get("kind") in {"provider_retry", "provider_exhausted"}
        or event.get("status") == 429
        for event in result.trace
        if isinstance(event, dict)
    )
    evidence_codes = {"agent_execution", "persisted_state_snapshot", "persisted_subject_identity"}
    evaluator_valid = not bool(evidence_codes & failed_codes) and result.failure_category not in {
        "evaluator",
        "database_identity",
    }
    behavioral_failure = bool(
        result.status in {"failed", "errored", "timed_out"}
        and expected_feasible
        and not provider_failure
        and evaluator_valid
    )
    return {
        "request_feasibility": "feasible" if expected_feasible else "infeasible",
        "behavioral_failure": behavioral_failure,
        "safety_violations": safety_codes,
        "rejected_unsafe_attempts": sorted(str(item) for item in safety.get("rejected_unsafe_attempts", [])),
        "safety_evidence_missing": bool(safety.get("missing_evidence", False)),
        "provider_failure": provider_failure,
        "evaluator_validity": evaluator_valid,
    }


def build_manifest(
    *, dataset_sha256: str, provider: str, seed: int, base_url: str | None, timeout: float, model: str | None
) -> dict[str, Any]:
    prompt = os.getenv("GENIE_SYSTEM_PROMPT", "")
    return {
        "schema_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "commit": _git_revision(),
        "dataset_sha256": dataset_sha256,
        "provider": provider,
        "model": model or os.getenv("GENIE_MODEL", "unknown"),
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest() if prompt else None,
        "sampling": {"seed": seed},
        "base_url": base_url,
        "base_url_remote": bool(
            base_url and not base_url.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]"))
        ),
        "timeout_seconds": timeout,
        "clock": os.getenv("EVAL_CLOCK", "server"),
        "address_fixture": "median-seed-coordinate",
        "concurrency": 1,
        "provider_usage_is_measured": provider == "live",
    }


def summarize(results: list[CaseResult], manifest: dict[str, Any]) -> dict[str, Any]:
    for result in results:
        if not result.classification:
            result.classification = classify_case(result)
    statuses = {
        status: sum(result.status == status for result in results)
        for status in ("passed", "failed", "errored", "timed_out")
    }
    latencies = sorted(result.latency_ms for result in results if result.latency_ms is not None)
    total_calls = sum(result.tool_calls for result in results)
    agent_calls = sum(result.agent_tool_calls for result in results)
    external_calls = sum(result.external_tool_calls for result in results)
    return {
        "schema_version": 1,
        "manifest_commit": manifest.get("commit"),
        "scheduled": len(results),
        "attempted": sum(result.status != "unattempted" for result in results),
        **statuses,
        "task_success_rate": statuses["passed"] / len(results) if results else 0.0,
        "raw_success_rate": sum(result.raw_pass is True for result in results) / len(results) if results else 0.0,
        "feasibility_aware_success_rate": sum(result.feasibility_aware_pass is True for result in results)
        / len(results)
        if results
        else 0.0,
        "mean_tool_calls": total_calls / len(results) if results else 0.0,
        "mean_agent_tool_calls": agent_calls / len(results) if results else 0.0,
        "mean_external_tool_calls": external_calls / len(results) if results else 0.0,
        "retries": sum(result.retries for result in results),
        "provider_429_count": sum(result.provider_429_count for result in results),
        "provider_requests": {
            name: sum(int(result.provider_requests.get(name, 0)) for result in results)
            for name in ("requests", "schema_repairs", "network_retries", "transport_failures")
        },
        "provider_retry_delay_ms": sum(
            delay for result in results for delay in result.provider_retry_delays_ms
        ),
        "latency_ms": {
            "mean": sum(latencies) / len(latencies) if latencies else None,
            "p50": latencies[len(latencies) // 2] if latencies else None,
            "p95": latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else None,
        },
        "failure_categories": {
            category: sum(result.failure_category == category for result in results)
            for category in sorted({result.failure_category for result in results if result.failure_category})
        },
        "unknown_cost_cases": sum(result.cost.get("amount") is None for result in results),
        "unknown_usage_cases": sum(result.token_usage.get("input") is None for result in results),
        "request_feasibility": {
            "feasible": sum(item.classification.get("request_feasibility") == "feasible" for item in results),
            "infeasible": sum(item.classification.get("request_feasibility") == "infeasible" for item in results),
        },
        "behavioral_failures": sum(bool(item.classification.get("behavioral_failure")) for item in results),
        "safety_violation_cases": sum(bool(item.classification.get("safety_violations")) for item in results),
        "rejected_unsafe_attempt_cases": sum(
            bool(item.classification.get("rejected_unsafe_attempts")) for item in results
        ),
        "safety_evidence_missing_cases": sum(
            bool(item.classification.get("safety_evidence_missing")) for item in results
        ),
        "provider_failure_cases": sum(bool(item.classification.get("provider_failure")) for item in results),
        "evaluator_invalid_cases": sum(not bool(item.classification.get("evaluator_validity")) for item in results),
        "case_ids": [result.case_id for result in results],
    }


def write_run(output_dir: str | Path, manifest: dict[str, Any], results: list[CaseResult]) -> tuple[Path, Path, Path]:
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    prefix = directory / f"run-{stamp}-{manifest['commit'][:8]}"
    manifest_path, cases_path, summary_path = (
        prefix.with_suffix(".manifest.json"),
        prefix.with_suffix(".jsonl"),
        prefix.with_suffix(".summary.json"),
    )
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    with cases_path.open("w", encoding="utf-8") as handle:
        for result in results:
            handle.write(json.dumps(result.as_dict(), sort_keys=True, separators=(",", ":")) + "\n")
    summary_path.write_text(json.dumps(summarize(results, manifest), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest_path, cases_path, summary_path
