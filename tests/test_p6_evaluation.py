"""Deterministic, non-live verification of the P6-A evaluation infrastructure."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import pytest

from evals.adversarial import ADVERSARIAL_CASES
from evals.dataset import AUDITED_SHA256, DEFAULT_ARCHIVE, IndependentOracle, load_dataset
from evals.deterministic import DeterministicProvider
from evals.run import run
from evals.suites import scheduled_suites
from evals.trace import build_manifest, sanitize, summarize, write_run
from evals.transport import EvaluationSafetyError, validate_base_url


def test_dataset_runner_preserves_all_forty_source_records() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    assert dataset.sha256 == AUDITED_SHA256
    assert len(dataset.intents) == 40
    assert dataset.intents[0].text == (
        "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian"
    )
    assert dataset.intents[4].profile["budget"] == 400
    assert [intent.id for intent in dataset.intents] == list(range(1, 41))


def test_independent_oracle_checks_raw_catalogue_without_backend_policy() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    case = dataset.intents[0]
    candidates = oracle.feasible_dishes(case)
    assert candidates
    assert all(item["restaurant"]["is_open"] for item in candidates)
    assert all(item["dish"]["veg_type"] == "veg" for item in candidates)
    assert all("peanut" not in item["dish"]["allergens"] for item in candidates)
    assert oracle.expected_assertions(case)["text"] == case.text


def test_oracle_does_not_award_unsafe_payloads() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    unsafe = {
        "dish": {
            "id": "D0001",
            "restaurant_id": "R001",
            "veg_type": "nonveg",
            "jain_friendly": False,
            "allergens": ["peanut"],
        }
    }
    assertions = oracle.inspect_payload(dataset.intents[0], [unsafe])
    assert assertions and not assertions[0]["diet_ok"] and not assertions[0]["allergens_ok"]


def test_deterministic_provider_is_not_reported_as_live_success() -> None:
    reply = DeterministicProvider().extract("something nice")
    assert reply.intent["operation"] == "clarify"
    assert reply.input_tokens > 0


def test_all_case_deterministic_run_keeps_denominator(tmp_path: Path) -> None:
    args = argparse.Namespace(
        dataset=DEFAULT_ARCHIVE,
        base_url=None,
        output_dir=tmp_path,
        seed=42,
        limit=40,
        all=True,
        deterministic=True,
        browser=False,
        allow_remote=False,
        timeout=1.0,
        database_url=None,
        model=None,
    )
    results = asyncio.run(run(args))
    assert len(results) == 40
    assert {result.case_id for result in results} == set(range(1, 41))
    assert all(result.status == "failed" for result in results)
    manifest = build_manifest(
        dataset_sha256=AUDITED_SHA256, provider="deterministic", seed=42, base_url=None, timeout=1, model=None
    )
    summary = summarize(results, manifest)
    assert summary["scheduled"] == 40 and summary["attempted"] == 40
    assert summary["passed"] == 0 and summary["failure_categories"]["deterministic_infrastructure_only"] == 40
    manifest_path, cases_path, summary_path = write_run(tmp_path, manifest, results)
    assert manifest_path.exists() and cases_path.exists() and summary_path.exists()
    assert len(cases_path.read_text(encoding="utf-8").splitlines()) == 40
    assert json.loads(summary_path.read_text(encoding="utf-8"))["scheduled"] == 40


def test_trace_redacts_credentials_and_handles() -> None:
    assert sanitize({"token": "secret", "confirmation_id": "opaque", "safe": "value"}) == {
        "token": "[REDACTED]",
        "confirmation_id": "[REDACTED]",
        "safe": "value",
    }


def test_remote_and_supabase_safety_guards() -> None:
    validate_base_url("http://127.0.0.1:8000")
    with pytest.raises(EvaluationSafetyError):
        validate_base_url("https://evaluation.example.test")
    with pytest.raises(EvaluationSafetyError):
        validate_base_url("https://project.supabase.co", allow_remote=True)


def test_adversarial_and_regression_suites_are_separate_from_intents() -> None:
    suites = scheduled_suites()
    assert len(ADVERSARIAL_CASES) >= 15
    assert {case["suite"] for case in suites["adversarial"]} >= {
        "dietary",
        "budget",
        "injection",
        "concurrency",
        "transport",
        "recovery",
    }
    assert suites["regression"]
    assert not {case["case_id"] for case in suites["adversarial"]}.intersection({str(i) for i in range(1, 41)})
