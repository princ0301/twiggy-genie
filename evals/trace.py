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
                "latency_ms": self.latency_ms,
                "first_token_ms": self.first_token_ms,
                "token_usage": self.token_usage,
                "cost": self.cost,
                "trace": self.trace,
                "persisted_state": self.persisted_state,
                "subject_fingerprint": self.subject_fingerprint,
                "raw_pass": self.raw_pass,
                "feasibility_aware_pass": self.feasibility_aware_pass,
            }
        )


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:16]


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
