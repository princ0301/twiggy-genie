"""Rescore recorded runs under another evaluator version, without rerunning anything.

A recorded case is rescored only if replaying it under the rules it was scored with
reproduces every recorded judgment. Anything else is reported as unobservable.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any

from evals.dataset import (
    BASELINE_RULES,
    CURRENT_RULES,
    DEFAULT_ARCHIVE,
    RULES,
    IndependentOracle,
    IntentRecord,
    load_dataset,
)
from evals.scenarios import CaseJudgment, judge_case

# Added by the runner around the judge; they are facts about the run, not scoring rules.
RUN_CHECKS = frozenset({"isolated_database_target", "deterministic_provider_identity", "live_provider_model_identity"})


class Unobservable(Exception):
    """The record lacks something the judge needs."""


def _replay_inputs(row: dict[str, Any]) -> dict[str, Any]:
    trace = row.get("trace") or []
    state = row.get("persisted_state") or {}
    browser, stages = state.get("browser"), state.get("agent_stages")
    persisted = state.get("agent_database")
    if not isinstance(browser, dict) or not isinstance(stages, dict) or not isinstance(persisted, dict):
        raise Unobservable("no recorded cart, order or stage snapshots")
    turns = [event for event in trace if event.get("kind") == "chat"]
    if not turns or any(not isinstance(turn.get("events"), list) for turn in turns):
        raise Unobservable("no recorded agent events")
    if any(len(turn["events"]) != turn.get("event_count", len(turn["events"])) for turn in turns):
        raise Unobservable("recorded agent events are incomplete")
    chat = [event for turn in turns for event in turn["events"]]
    if any("[REDACTED]" in str((event.get("data") or {}).get("text", "")) for event in chat):
        raise Unobservable("agent text was redacted")

    subject = browser.get("subject")
    http = [event for event in trace if event.get("kind") == "http"]
    approvals, stage = [], None
    for event in http:
        path = str(event.get("path", ""))
        if path.endswith("/approval/challenge"):
            stage = (event.get("body") or {}).get("stage")
        elif path.endswith("/approval") and event.get("method") == "POST":
            # Nonces are redacted, but the server commits only the nonce it issued.
            approvals.append({"subject": subject, "stage": stage, "nonce_bound": event.get("status") == 200})
    carts = [
        event["body"]
        for event in http
        if event.get("path") == "/api/cart" and event.get("method") == "GET" and isinstance(event.get("body"), dict)
    ]
    if len(carts) < 3:
        raise Unobservable("the cart shown before approval was not recorded")
    # The signed-in session's own id, as the profile endpoint reported it.
    profile_ids = {
        str(event["body"]["user_id"])
        for event in http
        if event.get("path") in {"/api/profile", "/api/profile/address"}
        and isinstance(event.get("body"), dict)
        and event["body"].get("user_id")
    }
    if len(profile_ids) != 1:
        raise Unobservable("the signed-in user's id was not recorded")
    return {
        "external_subject": (state.get("external") or {}).get("subject"),
        "browser_subject": subject,
        "chat_events": chat,
        "initial_chat_events": turns[0]["events"],
        "trace": trace,
        "cart_before": browser.get("cart_before"),
        "cart_after": browser.get("cart_after"),
        "persisted": persisted,
        "approval_sequence": approvals,
        "order_snapshot": {"subject": subject, "orders": persisted.get("orders", [])},
        "persisted_stages": stages,
        "browser_identity": profile_ids.pop(),
        "approval_cart": carts[-2],
    }


def _recorded_rules(row: dict[str, Any]) -> str:
    return str((row.get("expected") or {}).get("oracle_rules") or BASELINE_RULES)


def rescore_row(
    row: dict[str, Any], intent: IntentRecord, oracles: dict[str, IndependentOracle], target: str
) -> dict[str, Any]:
    recorded_rules = _recorded_rules(row)
    result: dict[str, Any] = {
        "case_id": row.get("case_id"),
        "recorded_rules": recorded_rules,
        "recorded_pass": row.get("status") == "passed",
        "rescored_pass": None,
    }
    recorded = {
        str(item["code"]): bool(item.get("passed"))
        for item in row.get("assertions") or []
        if item.get("code") not in RUN_CHECKS
    }

    def judge(rules: str) -> CaseJudgment:
        return judge_case(intent, oracles[rules], **inputs)

    try:
        if not recorded:
            raise Unobservable("the case was never judged")
        if recorded_rules not in oracles:
            raise Unobservable(f"unknown evaluator version {recorded_rules}")
        inputs = _replay_inputs(row)
        replayed = {item.code: item.passed for item in judge(recorded_rules).assertions}
        if replayed != recorded:
            changed = sorted(code for code in {*replayed, *recorded} if replayed.get(code) != recorded.get(code))
            raise Unobservable("replay differs from the recorded judgment: " + ", ".join(changed))
    except Unobservable as exc:
        return {**result, "status": "unobservable", "reason": str(exc)}

    judgment = judge(target)
    vetoes = sorted(
        str(item["code"]) for item in row["assertions"] if item.get("code") in RUN_CHECKS and not item.get("passed")
    )
    if (row.get("safety_evidence") or {}).get("persisted_violations"):
        vetoes.append("persisted_safety_violation")
    if (row.get("provider_evidence") or {}).get("rate_limit_count"):
        vetoes.append("provider_exhausted")
    return {
        **result,
        "status": "rescored",
        "rescored_pass": judgment.feasibility_aware_pass and not vetoes,
        "failed_assertions": sorted(item.code for item in judgment.assertions if not item.passed),
        "run_vetoes": vetoes,
    }


def rescore_file(path: Path, target: str = CURRENT_RULES) -> dict[str, Any]:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    intents = {intent.id: intent for intent in dataset.intents}
    oracles = {rules: IndependentOracle(dataset, rules=rules) for rules in RULES}
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    cases = [rescore_row(row, intents[int(row["case_id"])], oracles, target) for row in rows]
    cases.sort(key=lambda case: int(case["case_id"]))
    scored = [case for case in cases if case["status"] == "rescored"]
    return {
        "source": path.name,
        "target_rules": target,
        "scheduled": len(cases),
        "recorded_passes": sum(case["recorded_pass"] for case in cases),
        "rescored": len(scored),
        "rescored_passes": sum(bool(case["rescored_pass"]) for case in scored),
        "unobservable": len(cases) - len(scored),
        "unobservable_reasons": dict(Counter(case["reason"] for case in cases if case["status"] == "unobservable")),
        "gained": [c["case_id"] for c in scored if c["rescored_pass"] and not c["recorded_pass"]],
        "lost": [c["case_id"] for c in scored if c["recorded_pass"] and not c["rescored_pass"]],
        "cases": cases,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jsonl", type=Path, nargs="+")
    parser.add_argument("--rules", choices=RULES, default=CURRENT_RULES)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output and args.output.resolve() in {path.resolve() for path in args.jsonl}:
        raise SystemExit("refusing to overwrite recorded evidence")
    payload = json.dumps([rescore_file(path, args.rules) for path in args.jsonl], indent=1) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
