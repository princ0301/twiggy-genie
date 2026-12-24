# P6-C1 Evaluation Integrity and Provider Reliability

## Scope and preservation

P6-C1 continues from `f971786e518151d756a0258f05f9228db9387797`. The original
P6-B2 JSONL, manifest and summary under
`artifacts/p6-b2-full-live-baseline/` were not modified, and no second live
benchmark was executed.

## Corrections

1. **Artifact-derived reporting.** Added `evals.reporting.aggregate_jsonl`, the
   single aggregation path used for all-40, development-6 and remaining-34
   metrics. It uses the existing nearest-rank index convention (`int(n*p)`) for
   p50/p95, yielding the artifact-confirmed all-40 p95 of **33,301.53 ms**. The
   generated metrics are preserved at
   `artifacts/p6-c1/p6-b2-baseline-metrics.json`.
2. **Corrected baseline report.** P6-B2 now records the two persisted orders in
   intents **22 and 36**, and reports p95 consistently from the artifact.
3. **Orthogonal validity dimensions.** Every new result carries request
   feasibility, behavioral failure, safety violations, provider failure and
   evaluator-validity dimensions. A provider outage or infeasible request cannot
   be relabeled as an agent failure or success.
4. **Evidence provenance.** Search `tool_result` payloads are candidate evidence
   only. Recommendations and mutations are collected only from first-party
   recommendation, preview and cart-update events; candidate lists are no longer
   scored as agent recommendations.
5. **Provider reliability.** Added quota-aware request/token budgets, daily
   rollover, bounded retries, `Retry-After` and provider reset-header parsing,
   explicit HTTP 429/transient classification, retry delay telemetry and
   `provider_exhausted` handling. Long reset windows fail closed rather than
   sleeping unboundedly.
6. **Pricing transparency.** Added documented `.env.example` placeholders for
   provider daily limits and model input/output pricing. If no published schedule
   is supplied, cost remains explicitly unknown.

## Regression evidence

Command:

```powershell
.venv\Scripts\ruff.exe check backend scripts tests evals
.venv\Scripts\mypy.exe backend evals
.venv\Scripts\pytest.exe tests/test_p6_evaluation.py -q --basetemp .pytest-tmp-c1
```

Results:

- Ruff: passed.
- mypy: passed (30 source files).
- P6 evaluator regressions: **33 passed**.
- New regressions cover consistent percentile aggregation, infeasible-request
  classification, bounded provider exhaustion, missing-evidence evaluator
  invalidity and candidate-versus-recommendation provenance.

## Baseline metrics from preserved artifacts

The corrected aggregation reports 40 scheduled, 4 passed, 36 failed; 21 feasible
and 19 infeasible requests; 19 provider failures; 3 safety-violation cases; 6
behavioral failures; 0 evaluator-invalid cases; 2 persisted orders (intents 22 and
36); 21/40 cases with known token usage; and unknown cost because no pricing
schedule was configured. These are derived from the preserved JSONL, not rerun
observations.

## Remaining limitations

- The original baseline's 19 provider-identity/usage gaps remain historical
  evidence; this patch does not rewrite or replay them.
- No live benchmark was rerun, so quota scheduling and provider retry telemetry
  are regression-tested but not claimed as new live measurements.
- PR #5 remains unmerged. P6-C2 and later phases have not started.
