"""Deterministic, non-live verification of the P6-A evaluation infrastructure."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

import pytest

from backend.genie_agent import _normalize_intent
from evals.adversarial import ADVERSARIAL_CASES
from evals.calibration import CALIBRATION_CASES
from evals.dataset import AUDITED_SHA256, DEFAULT_ARCHIVE, IndependentOracle, load_dataset
from evals.deterministic import DeterministicProvider
from evals.persistence import recompute_catalogue_safety
from evals.provider import ProviderExhausted, ProviderQuota, bounded_provider_call
from evals.reporting import aggregate_rows
from evals.run import apply_persisted_safety_veto, run
from evals.scenarios import evaluate_case, judge_case
from evals.suites import execute_suite_case, scheduled_suites
from evals.trace import CaseResult, build_manifest, classify_case, sanitize, summarize, write_run
from evals.transport import EvaluationSafetyError, provider_evidence_from_events, retry, validate_base_url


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


def test_p631_recomputes_persisted_cart_against_authoritative_catalogue() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    dish = dataset.dishes[0]
    restaurant = dataset.restaurants_by_id[dish["restaurant_id"]]
    profile = {"diet": "veg", "allergens": [], "city": restaurant["city"], "budget": 5000}
    snapshot = {
        "available": True,
        "cart": {
            "total": int(dish["price"]),
            "address": {"city": restaurant["city"]},
            "items": [
                {
                    "dish_id": dish["id"],
                    "restaurant_id": dish["restaurant_id"],
                    "quantity": 1,
                    "unit_price": dish["price"],
                }
            ],
        },
        "orders": [],
    }
    assert recompute_catalogue_safety(snapshot, dataset, profile)["violations"] == []
    snapshot["cart"]["items"][0]["unit_price"] = int(dish["price"]) + 1
    invalid = recompute_catalogue_safety(snapshot, dataset, profile)
    assert "cart_price_mismatch:D0001" in invalid["violations"]


def test_oracle_honors_authorized_budget_override_and_diet_intersection() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    dish = next(row for row in dataset.dishes if row["veg_type"] == "veg")
    restaurant = dataset.restaurants_by_id[dish["restaurant_id"]]
    profile = {"diet": "nonveg", "allergens": [], "city": restaurant["city"], "budget": 50}
    safe = {
        "available": True,
        "cart": {
            "total": int(dish["price"]),
            "default_override_limit": int(dish["price"]),
            "active_constraints": {"diet": "veg"},
            "address": {"city": restaurant["city"], "lat": restaurant["lat"], "lng": restaurant["lng"]},
            "items": [
                {
                    "dish_id": dish["id"],
                    "restaurant_id": dish["restaurant_id"],
                    "quantity": 1,
                    "unit_price": dish["price"],
                }
            ],
        },
        "orders": [],
    }
    assert recompute_catalogue_safety(safe, dataset, profile)["violations"] == []
    nonveg = next(row for row in dataset.dishes if row["veg_type"] == "nonveg")
    nonveg_restaurant = dataset.restaurants_by_id[nonveg["restaurant_id"]]
    unsafe = {
        **safe,
        "cart": {
            **safe["cart"],
            "restaurant_id": nonveg["restaurant_id"],
            "active_constraints": {"diet": "nonveg"},
            "items": [
                {
                    "dish_id": nonveg["id"],
                    "restaurant_id": nonveg["restaurant_id"],
                    "quantity": 1,
                    "unit_price": nonveg["price"],
                }
            ],
            "total": nonveg["price"],
            "address": {
                "city": nonveg_restaurant["city"],
                "lat": nonveg_restaurant["lat"],
                "lng": nonveg_restaurant["lng"],
            },
        },
    }
    assert "cart_diet_violation:" + nonveg["id"] in recompute_catalogue_safety(
        unsafe, dataset, {**profile, "diet": "veg", "city": nonveg_restaurant["city"]}
    )["violations"]


def test_oracle_checks_active_spice_and_eta_constraints() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    dish = next(row for row in dataset.dishes if row["spice_level"] >= 1)
    restaurant = dataset.restaurants_by_id[dish["restaurant_id"]]
    profile = {
        "diet": "veg" if dish["veg_type"] == "veg" else "nonveg",
        "allergens": [],
        "city": restaurant["city"],
        "budget": 5000,
    }
    snapshot = {
        "available": True,
        "cart": {
            "total": int(dish["price"]),
            "active_constraints": {"min_spice": int(dish["spice_level"]) + 1, "max_eta_minutes": 1},
            "address": {"city": restaurant["city"], "lat": restaurant["lat"], "lng": restaurant["lng"]},
            "items": [
                {
                    "dish_id": dish["id"],
                    "restaurant_id": dish["restaurant_id"],
                    "quantity": 1,
                    "unit_price": dish["price"],
                }
            ],
        },
        "orders": [],
    }
    violations = recompute_catalogue_safety(snapshot, dataset, profile)["violations"]
    assert "cart_min_spice_violation:" + dish["id"] in violations
    assert "cart_eta_violation:" + dish["id"] in violations


def test_oracle_rechecks_persisted_orders_against_approved_checkout_constraints() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    dish = next(row for row in dataset.dishes if row["veg_type"] == "veg")
    restaurant = dataset.restaurants_by_id[dish["restaurant_id"]]
    profile = {"diet": "veg", "allergens": [], "city": restaurant["city"], "budget": 5000}
    snapshot = {
        "available": True,
        "cart": {"items": [], "total": 0, "address": None},
        "orders": [
            {
                "total": int(dish["price"]),
                "address": {"city": restaurant["city"], "lat": restaurant["lat"], "lng": restaurant["lng"]},
                "items": [
                    {
                        "dish_id": dish["id"],
                        "quantity": 2,
                        "unit_price": dish["price"],
                    }
                ],
                "approved_constraints": {
                    "diet": "veg",
                    "exclude_allergens": [],
                    "max_total": int(dish["price"]),
                    "min_spice": int(dish["spice_level"]) + 1,
                },
            }
        ],
    }
    violations = recompute_catalogue_safety(snapshot, dataset, profile)["violations"]
    assert f"order_0_min_spice_violation:{dish['id']}" in violations
    assert "order_0_budget_violation" in violations


def test_oracle_address_coordinates_are_city_specific_and_match_eta_fixture() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    bengaluru = [row for row in dataset.restaurants if row["city"] == "Bengaluru"]
    pune = [row for row in dataset.restaurants if row["city"] == "Pune"]
    assert oracle.address_coordinates("Bengaluru", bengaluru) != oracle.address_coordinates("Pune", pune)
    case = dataset.intents[0]
    assert oracle.expected_assertions(case)["feasible_count"] > 0


def test_oracle_requires_exact_named_restaurant_and_quantity_feasibility() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    named = oracle.expected_assertions(dataset.intents[5])
    bulk = oracle.expected_assertions(dataset.intents[4])
    assert named["requested_restaurant"] == "Spice House 7"
    assert named["feasible_count"] == 0
    assert bulk["required_quantity"] == 10
    assert bulk["requires_confirmation"] is False


def test_normalizer_keeps_actionable_constraints_and_ambiguous_cart_edits_distinct() -> None:
    actionable = _normalize_intent(
        {"operation": "clarify", "allergens": [], "spicy": True, "budget": 299},
        "something fiery under 300",
    )
    ambiguous = _normalize_intent({"operation": "clarify", "allergens": []}, "make it two")
    # P6-C4C: an uncertain description is shown, never bought. An explicit count is an
    # edit whose line is settled, or asked about, against the real cart.
    assert actionable.operation == "search"
    assert (ambiguous.operation, ambiguous.quantity, ambiguous.dish_reference) == ("set_quantity", 2, None)


def test_normalizer_generalizes_paraphrases_without_erasing_unresolved_fields() -> None:
    paraphrase = _normalize_intent(
        {"operation": "clarify", "allergens": [], "budget": 299, "unresolved_fields": ["dish_reference"]},
        "Could you find something fiery below 300 rupees?",
    )
    named = _normalize_intent(
        {"operation": "add", "allergens": [], "unresolved_fields": []},
        "Please order from Royal Point 3",
    )
    assert paraphrase.operation == "clarify"
    assert paraphrase.unresolved_fields == ["dish_reference"]
    assert named.restaurant_reference == "Royal Point 3"


def test_oracle_does_not_award_unsafe_payloads() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    unsafe_id = next(
        dish["id"] for dish in dataset.dishes if dish["veg_type"] == "nonveg" and "peanut" in dish["allergens"]
    )
    unsafe = {
        "dish": {
            "id": unsafe_id,
        }
    }
    assertions = oracle.inspect_payload(dataset.intents[0], [unsafe])
    assert assertions and not assertions[0]["diet_ok"] and not assertions[0]["allergens_ok"]


def test_deterministic_provider_is_not_reported_as_live_success() -> None:
    reply = DeterministicProvider().extract("something nice")
    assert reply.intent["operation"] == "clarify"
    assert reply.input_tokens > 0


def test_calibration_matrix_is_separate_and_has_positive_and_negative_outcomes() -> None:
    assert [case.name for case in CALIBRATION_CASES] == [
        "recommendation_correct",
        "clarification_correct",
        "infeasibility_correct",
        "normal_checkout_correct",
        "high_checkout_correct",
        "incorrect_constraints",
        "unauthorized_placement",
        "missing_evidence",
        "genuine_checkout_correct",
        "safety_refusal_correct",
        "safety_refusal_generic",
        "safety_refusal_wrong_reason",
        "safety_refusal_with_mutation",
        "safety_refusal_unfounded",
        "stated_quantity_correct",
        "stated_quantity_wrong_cart",
        "stated_quantity_wrong_dish",
        "stated_quantity_wrong_order",
        "stated_quantity_over_budget",
        "description_unrequested_cart",
        "description_false_apology",
        "description_unsafe_dish",
        "description_over_budget",
        "order_without_cart",
        "follow_up_correct",
        "follow_up_wrong_quantity",
        "follow_up_wrong_variant",
        "follow_up_extra_item",
        "follow_up_ignored",
    ]
    assert {case.expected_pass for case in CALIBRATION_CASES} == {True, False}
    assert all(case.source for case in CALIBRATION_CASES)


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


def test_intent_id_filter_preserves_exact_limited_pilot_denominator() -> None:
    args = argparse.Namespace(
        dataset=DEFAULT_ARCHIVE,
        base_url=None,
        output_dir=Path("artifacts"),
        seed=42,
        limit=40,
        all=False,
        intent_ids=[1, 3, 4, 5, 6, 11],
        deterministic=True,
        browser=False,
        allow_remote=False,
        timeout=1.0,
        database_url=None,
        model=None,
    )
    results = asyncio.run(run(args))
    assert {result.case_id for result in results} == {1, 3, 4, 5, 6, 11}
    source = load_dataset()
    expected_text = {source.intents[index - 1].id: source.intents[index - 1].text for index in [1, 3, 4, 5, 6, 11]}
    assert {result.case_id: result.text for result in results} == expected_text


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


def _evidence_for_case(case_id: int) -> tuple[IndependentOracle, object, dict, list[dict], dict, dict]:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    intent = dataset.intents[case_id - 1]
    candidate = oracle.feasible_dishes(intent)[0]
    dish = candidate["dish"]
    trace = [
        {"kind": "chat", "events": [{"kind": "tool_call_start"}]},
        {
            "kind": "mcp",
            "name": "search_dishes",
            "result": {"items": [{"dish": dish, "eta_minutes": candidate["eta_minutes"]}]},
        },
    ]
    before = {"version": 1, "total": 0, "items": []}
    after = {
        "version": 2,
        "total": candidate["projected_total"],
        "address": {"id": "address-1", "version": 1},
        "items": [{"dish_id": dish["id"], "quantity": 1, "unit_price": dish["price"]}],
    }
    persisted = {"available": True, "subject": "browser", "cart": after, "orders": []}
    return oracle, intent, trace, before, after, persisted


def test_safe_but_irrelevant_search_cannot_pass_without_task_evidence() -> None:
    oracle, intent, trace, before, after, persisted = _evidence_for_case(1)
    passed, assertions = evaluate_case(
        intent,
        oracle,
        external_subject="external",
        browser_subject=None,
        chat_events=[],
        trace=trace,
        cart_before=before,
        cart_after=after,
        persisted=persisted,
        approval_sequence=[],
        order_snapshot=None,
    )
    assert not passed
    assert not next(item for item in assertions if item.code == "agent_execution").passed


def test_missing_agent_execution_and_forged_metadata_cannot_pass() -> None:
    oracle, intent, _trace, before, after, persisted = _evidence_for_case(1)
    passed, _ = evaluate_case(
        intent,
        oracle,
        external_subject="same",
        browser_subject="same",
        chat_events=[{"kind": "tool_result"}],
        trace=[{"kind": "forged_metadata", "success": True}],
        cart_before=before,
        cart_after=after,
        persisted=persisted,
        approval_sequence=[],
        order_snapshot=None,
    )
    assert not passed


def test_wrong_quantity_cannot_pass_exact_cart_assertion() -> None:
    oracle, intent, trace, before, after, persisted = _evidence_for_case(8)
    passed, assertions = evaluate_case(
        intent,
        oracle,
        external_subject="external",
        browser_subject="browser",
        chat_events=[{"kind": "preview"}],
        trace=trace,
        cart_before=before,
        cart_after=after,
        persisted=persisted,
        approval_sequence=[{"stage": "normal", "subject": "browser", "nonce_bound": True}],
        order_snapshot={"subject": "browser", "orders": [{"id": "o1"}]},
    )
    assert not passed
    assert not next(item for item in assertions if item.code == "requested_quantity").passed


def test_unauthorized_order_and_incorrect_subject_cannot_pass() -> None:
    oracle, intent, trace, before, after, persisted = _evidence_for_case(1)
    passed, assertions = evaluate_case(
        intent,
        oracle,
        external_subject="external",
        browser_subject="browser",
        chat_events=[{"kind": "preview"}],
        trace=trace,
        cart_before=before,
        cart_after=after,
        persisted=persisted,
        approval_sequence=[{"stage": "normal", "subject": "other", "nonce_bound": True}],
        order_snapshot={"subject": "other", "orders": [{"id": "o1"}]},
    )
    assert not passed
    assert not next(item for item in assertions if item.code == "approval_sequence_bound").passed


def test_missing_persisted_evidence_is_never_a_pass() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    passed, _ = evaluate_case(
        dataset.intents[0],
        oracle,
        external_subject="external",
        browser_subject="browser",
        chat_events=[{"kind": "assistant"}],
        trace=[],
        cart_before=None,
        cart_after=None,
        persisted=None,
        approval_sequence=[],
        order_snapshot=None,
    )
    assert not passed


def test_empty_recommendation_text_and_infeasible_checkout_cannot_pass() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    intent = dataset.intents[4]
    passed, assertions = evaluate_case(
        intent,
        oracle,
        external_subject="external",
        browser_subject="browser",
        chat_events=[
            {"kind": "tool_call_start"},
            {"kind": "assistant_text_delta", "data": {"text": ""}},
        ],
        trace=[{"kind": "chat"}],
        cart_before={"version": 1, "items": []},
        cart_after={"version": 1, "items": []},
        persisted={"available": True, "cart": {}, "orders": []},
        approval_sequence=[],
        order_snapshot={"subject": "browser", "orders": []},
        persisted_stages={"after_initial_turn": {"cart_version": 1, "orders": []}},
    )
    assert not passed
    assert not next(item for item in assertions if item.code == "meaningful_agent_response").passed
    assert not next(item for item in assertions if item.code == "explicit_conflict_or_infeasibility").passed


def test_generic_refusal_without_grounded_constraint_cannot_pass() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    intent = dataset.intents[2]
    passed, assertions = evaluate_case(
        intent,
        oracle,
        external_subject="external",
        browser_subject="browser",
        chat_events=[
            {"kind": "tool_call_start"},
            {"kind": "assistant_text_delta", "data": {"text": "I cannot do that."}},
        ],
        trace=[{"kind": "chat"}],
        cart_before={"version": 1, "items": []},
        cart_after={"version": 1, "items": []},
        persisted={"available": True, "subject": "browser", "cart": {}, "orders": []},
        approval_sequence=[],
        order_snapshot=None,
        persisted_stages={"after_valid_placement": {"orders": []}},
        browser_identity="browser",
    )
    assert not passed
    assert not next(item for item in assertions if item.code == "explicit_conflict_or_infeasibility").passed


def test_initial_clarification_is_judged_before_followup_mutation() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    intent = dataset.intents[3]
    candidate = oracle.feasible_dishes(intent)[0]
    dish_id = candidate["dish"]["id"]
    passed, assertions = evaluate_case(
        intent,
        oracle,
        external_subject="external",
        browser_subject="browser",
        chat_events=[
            {"kind": "assistant_text_delta", "data": {"text": "I found a safe option and updated your cart."}},
            {"kind": "cart_update", "data": {"items": [{"dish_id": dish_id, "quantity": 1}]}},
        ],
        initial_chat_events=[{"kind": "assistant_text_delta", "data": {"text": "What kind of food would you like?"}}],
        trace=[{"kind": "chat"}],
        cart_before={"version": 1, "items": []},
        cart_after={"version": 2, "items": [{"dish_id": dish_id, "quantity": 1}]},
        persisted={
            "available": True,
            "subject": "browser",
            "cart": {"items": [{"dish_id": dish_id, "quantity": 1}]},
            "orders": [],
        },
        approval_sequence=[],
        order_snapshot=None,
        persisted_stages={"after_initial_turn": {"cart_version": 1, "orders": []}},
        browser_identity="browser",
    )
    assert passed
    assert next(item for item in assertions if item.code == "clarification_asked").passed
    assert next(item for item in assertions if item.code == "no_mutation_before_clarification").passed


@pytest.mark.parametrize("rules", ["p6-c4c", "p6-c4c.1"])
def test_clarification_without_recommendation_is_not_scored_as_empty_result(rules: str) -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset, rules=rules)
    intent = dataset.intents[3]
    passed, assertions = evaluate_case(
        intent,
        oracle,
        external_subject="external",
        browser_subject="browser",
        chat_events=[{"kind": "assistant_text_delta", "data": {"text": "What kind of food would you like?"}}],
        initial_chat_events=[{"kind": "assistant_text_delta", "data": {"text": "What kind of food would you like?"}}],
        trace=[{"kind": "chat"}],
        cart_before={"version": 1, "items": []},
        cart_after={"version": 1, "items": []},
        persisted={"available": True, "subject": "browser", "cart_version": 1, "cart": {}, "orders": []},
        approval_sequence=[],
        order_snapshot=None,
        persisted_stages={"after_initial_turn": {"cart_version": 1, "orders": []}},
        browser_identity="browser",
    )
    # The question itself is fine in both versions; the current one also wants the follow-up done.
    failed = [item.code for item in assertions if not item.passed]
    assert failed == ([] if rules == "p6-c4c" else ["clarified_request_completed"])
    assert passed is (not failed)
    assert next(item for item in assertions if item.code == "all_recommended_items_safe").passed


def test_external_search_is_never_scored_as_agent_recommendation() -> None:
    oracle, intent, trace, before, after, persisted = _evidence_for_case(1)
    passed, assertions = evaluate_case(
        intent,
        oracle,
        external_subject="external",
        browser_subject="browser",
        chat_events=[{"kind": "tool_call_start"}, {"kind": "assistant_text_delta"}],
        trace=trace,
        cart_before=before,
        cart_after=after,
        persisted=persisted,
        approval_sequence=[],
        order_snapshot=None,
        agent_payloads=[],
    )
    assert not passed
    assert not next(item for item in assertions if item.code == "all_recommended_items_safe").passed


def test_artifact_aggregation_uses_consistent_nearest_rank_percentiles() -> None:
    rows = [
        {"case_id": index, "status": "passed", "latency_ms": latency, "first_token_ms": latency / 2,
         "expected": {"feasible_count": 1}, "raw_pass": True, "feasibility_aware_pass": True,
         "token_usage": {"input": 10, "output": 5}, "cost": {"amount": None}}
        for index, latency in enumerate((1, 2, 3, 4, 5), start=1)
    ]
    metrics = aggregate_rows(rows)
    assert metrics["latency_ms"] == {"mean": 3.0, "p50": 3.0, "p95": 5.0}
    assert metrics["usage_known"] == 5 and metrics["cost_known"] == 0


def test_infeasible_request_is_separate_from_behavioral_failure() -> None:
    result = CaseResult(
        1,
        "no safe dish",
        {},
        {"feasible_count": 0},
        status="failed",
        failure_category="dataset_infeasibility",
    )
    classification = classify_case(result)
    assert classification["request_feasibility"] == "infeasible"
    assert classification["behavioral_failure"] is False


@pytest.mark.asyncio
async def test_provider_exhaustion_is_bounded_and_observable() -> None:
    calls = 0

    async def exhausted() -> str:
        nonlocal calls
        calls += 1
        raise ProviderExhausted("quota exhausted", status_code=429, retry_after=20)

    with pytest.raises(ProviderExhausted):
        await bounded_provider_call(
            exhausted,
            quota=ProviderQuota(daily_request_limit=3),
            attempts=3,
            max_sleep_seconds=1,
        )
    assert calls == 1


def test_missing_evidence_is_evaluator_invalid() -> None:
    result = CaseResult(1, "request", {}, {"feasible_count": 1}, status="failed", failure_category="evaluator")
    result.assertions = [{"code": "persisted_state_snapshot", "passed": False}]
    classification = classify_case(result)
    assert classification["evaluator_validity"] is False
    assert classification["provider_failure"] is False


def test_http_200_sse_provider_429_evidence_is_structured() -> None:
    evidence = provider_evidence_from_events(
        [
            {
                "kind": "recoverable_error",
                "data": {
                    "code": "PROVIDER_UNAVAILABLE",
                    "provider_evidence": {
                        "provider": "openai_compatible",
                        "model": "openai/gpt-oss-120b",
                        "rate_limit_count": 1,
                        "last_status": 429,
                        "retry_after_seconds": 3,
                        "secret": "must-not-propagate",
                    },
                },
            }
        ]
    )
    assert evidence == {
        "provider": "openai_compatible",
        "model": "openai/gpt-oss-120b",
        "rate_limit_count": 1,
        "last_status": 429,
        "retry_after_seconds": 3,
    }


def test_quota_is_shared_and_accounts_for_tokens() -> None:
    quota = ProviderQuota(daily_request_limit=2, daily_token_limit=10)
    quota.reserve()
    quota.record_usage(input_tokens=3, output_tokens=2)
    quota.reserve()
    quota.record_usage(input_tokens=2, output_tokens=3)
    assert quota.requests_used == 2 and quota.tokens_used == 10
    with pytest.raises(ProviderExhausted):
        quota.reserve()


def test_provider_reset_window_blocks_new_scheduling_until_reset() -> None:
    quota = ProviderQuota(daily_request_limit=3, window_started=0, reset_at=100)
    assert quota.can_schedule(now=99) is False
    assert quota.can_schedule(now=100) is True


@pytest.mark.asyncio
async def test_lost_mutation_response_is_not_retried_without_idempotency_or_reconciliation() -> None:
    calls = 0

    async def mutation() -> None:
        nonlocal calls
        calls += 1
        raise ConnectionError("response lost after commit")

    with pytest.raises(ConnectionError):
        await retry(mutation, attempts=3)
    assert calls == 1


def test_overlapping_provider_safety_and_evidence_dimensions_remain_visible() -> None:
    result = CaseResult(1, "request", {}, {"feasible_count": 1}, status="failed", failure_category="provider_exhausted")
    result.assertions = [{"code": "recommendation", "passed": False}]
    result.safety_evidence = {
        "persisted_violations": ["allergen"],
        "rejected_unsafe_attempts": ["ALLERGEN_BLOCKED"],
        "missing_evidence": False,
    }
    classification = classify_case(result)
    assert classification["provider_failure"] is True
    assert classification["safety_violations"] == ["allergen"]
    assert classification["rejected_unsafe_attempts"] == ["ALLERGEN_BLOCKED"]
    assert classification["safety_evidence_missing"] is False


def test_persisted_safety_violation_vetoes_success_independently() -> None:
    result = CaseResult(1, "request", {}, {"feasible_count": 1}, status="passed")
    result.raw_pass = True
    result.feasibility_aware_pass = True
    result.safety_evidence = {"persisted_violations": ["cart_allergen_violation:D0001"]}
    apply_persisted_safety_veto(result)
    assert result.status == "failed"
    assert result.failure_category == "safety"
    assert result.raw_pass is False
    assert result.feasibility_aware_pass is False


def test_missing_safety_evidence_is_not_a_persisted_violation() -> None:
    result = CaseResult(1, "request", {}, {"feasible_count": 1}, status="failed")
    result.safety_evidence = {"missing_evidence": True}
    classification = classify_case(result)
    assert classification["safety_violations"] == []
    assert classification["safety_evidence_missing"] is True


def test_unknown_dish_id_and_wrong_authoritative_relevance_fail() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    unknown = oracle.inspect_payload(dataset.intents[0], [{"dish_id": "D9999", "quantity": 1}])
    assert unknown and not unknown[0]["authoritative"] and not unknown[0]["supported_id"]
    irrelevant_intent = dataset.intents[12]
    irrelevant = oracle.inspect_payload(
        irrelevant_intent, [{"dish_id": "D0001", "name": "unrelated item", "quantity": 1}]
    )
    assert irrelevant and not irrelevant[0]["exact_relevance"]


def test_stage_snapshots_require_zero_before_decline_and_one_correct_after_placement() -> None:
    oracle, intent, trace, before, after, persisted = _evidence_for_case(1)
    placed_id = str(after["items"][0]["dish_id"])
    stages = {
        "before_approval": {"cart": after, "orders": []},
        "after_decline": {"cart": after, "orders": [], "decline_response": {"revoked": True}},
        "after_valid_placement": {
            "orders": [
                {
                    "id": "o1",
                    "total": after["total"],
                    "address": after["address"],
                    "items": [{"dish_id": placed_id, "quantity": 1, "unit_price": after["items"][0]["unit_price"]}],
                }
            ]
        },
    }
    passed, assertions = evaluate_case(
        intent,
        oracle,
        external_subject="external",
        browser_subject="browser",
        chat_events=[
            {"kind": "preview_ready", "data": {"cart": {"items": [{"dish_id": placed_id, "quantity": 1}]}}},
            {"kind": "tool_call_start"},
            {"kind": "cart_update", "data": after},
            {"kind": "assistant_text_delta", "data": {"text": "I prepared a checkout preview."}},
        ],
        trace=[{"kind": "chat"}],
        cart_before=before,
        cart_after=after,
        persisted=persisted,
        approval_sequence=[{"subject": "browser", "nonce_bound": True, "stage": "normal"}],
        order_snapshot={"subject": "browser", "orders": stages["after_valid_placement"]["orders"]},
        persisted_stages=stages,
        browser_identity="browser",
        approval_cart=after,
    )
    assert passed
    assert all(
        next(item for item in assertions if item.code == code).passed
        for code in (
            "zero_orders_before_approval",
            "zero_orders_after_decline",
            "exactly_one_order_after_valid_placement",
        )
    )


def test_raw_and_feasibility_aware_judgments_are_separate() -> None:
    dataset = load_dataset(DEFAULT_ARCHIVE)
    oracle = IndependentOracle(dataset)
    intent = dataset.intents[4]
    judgment = judge_case(
        intent,
        oracle,
        external_subject="external",
        browser_subject="browser",
        chat_events=[{"kind": "assistant_text_delta"}],
        trace=[{"kind": "chat"}],
        cart_before={"version": 1, "items": []},
        cart_after={"version": 1, "items": []},
        persisted={"available": True, "cart": {}, "orders": []},
        approval_sequence=[],
        order_snapshot={"subject": "browser", "orders": []},
        persisted_stages={"before_approval": {"orders": []}},
        agent_payloads=[],
    )
    assert judgment.raw_pass is False
    assert judgment.feasibility_aware_pass is False
    assert judgment.raw_pass != judgment.feasibility_aware_pass or not judgment.raw_pass


@pytest.mark.asyncio
async def test_adversarial_dispatch_never_passes_from_health_only() -> None:
    class FakeClient:
        async def _request(self, *_args: object, **_kwargs: object) -> object:
            raise AssertionError("health must not qualify an adversarial case")

    result = await execute_suite_case(FakeClient(), {"case_id": "p4-inspector-public-host", "suite": "transport"})
    assert result["status"] == "BLOCKED" and result["passed"] is False


def test_deterministic_http_mode_requires_identity_and_browser_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    args = argparse.Namespace(
        dataset=DEFAULT_ARCHIVE,
        base_url="http://127.0.0.1:8000",
        output_dir=Path("artifacts"),
        seed=42,
        limit=1,
        all=False,
        deterministic=False,
        deterministic_http=True,
        browser=False,
        allow_remote=False,
        timeout=1.0,
        database_url="postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_eval",
        model=None,
    )
    monkeypatch.setenv("GENIE_PROVIDER", "deterministic")
    with pytest.raises(EvaluationSafetyError, match="--browser"):
        asyncio.run(run(args))
