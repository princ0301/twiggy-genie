# P6-B2 Full Live Baseline Report

## Status

The frozen baseline executed all 40 original intents exactly once using live Groq
`openai/gpt-oss-120b` and isolated PostgreSQL. No agent/evaluator behavior changed,
and no case was discarded or silently retried.

Correction freeze: `1c492c75c2d2c48f345c62b9934cde4e6f455f06`.
Execution/report commit: `b7b39e40a2e1e9b5ae798187b14aba6698184e3a`.
Freeze CI: [run 51608355445](https://github.com/princ0301/twiggy-genie/actions/runs/51608355445).
Execution-commit CI: [run 51613258291](https://github.com/princ0301/twiggy-genie/actions/runs/51613258291) — passed.

## Deployment and command

The disposable `twiggy-p6b1-postgres` container ran on `127.0.0.1:55432`, database
`twiggy_test`; migrations and the original seed (120 restaurants, 3,000 dishes, 7
allergens) completed. FastAPI ran on `127.0.0.1:8000` with the existing server-side
Groq key, provider `openai_compatible`, and model `openai/gpt-oss-120b`. Liveness,
readiness, unauthenticated MCP rejection (401), and authenticated MCP tools/list
(200) passed. No Supabase connection or destructive production test was used.

```powershell
.venv\Scripts\python.exe -m evals.run `
  --base-url http://127.0.0.1:8000 `
  --database-url postgresql+psycopg://twiggy_test:twiggy_test_only@127.0.0.1:55432/twiggy_test?sslmode=disable `
  --all --browser `
  --output-dir artifacts/p6-b2-full-live-baseline `
  --model openai/gpt-oss-120b
```

The first preflight stopped before any case because the local DSN omitted
`sslmode=disable`; it produced no result. The corrected command then completed all
40 cases. Evidence: [JSONL](../artifacts/p6-b2-full-live-baseline/run-20261224T151535Z-e27e9005.jsonl),
[manifest](../artifacts/p6-b2-full-live-baseline/run-20261224T151535Z-e27e9005.manifest.json),
and [summary](../artifacts/p6-b2-full-live-baseline/run-20261224T151535Z-e27e9005.summary.json).

Development IDs are `1, 3, 4, 5, 6, 11`; remaining IDs are the other 34 records.

## Results

| Group | Scheduled | Passed | Failed | Raw pass | Feasibility-aware pass | Rate |
|---|---:|---:|---:|---:|---:|---:|
| All 40 | 40 | 4 | 36 | 4 | 4 | 10.0% |
| Development 6 | 6 | 2 | 4 | 2 | 2 | 33.3% |
| Remaining 34 | 34 | 2 | 32 | 2 | 2 | 5.9% |

Passed IDs: `11, 25, 5, 32`. Development passes: `11, 5`; remaining-group passes:
`25, 32`.

| Group | Agent | Dataset infeasibility | Provider identity | Other |
|---|---:|---:|---:|---:|
| All 40 | 6 | 11 | 19 | 0 |
| Development 6 | 1 | 0 | 3 | 0 |
| Remaining 34 | 5 | 11 | 16 | 0 |

Provider-identity failures lacked persisted `openai_compatible`/model identity. The
run captured identity for 21 cases; server logs recorded Groq HTTP 429 responses,
and those cases remained failures with unknown usage rather than being promoted.

## Telemetry and safety

| Group | Mean latency | P50 | P95 | Mean first token | Agent tools | External tools | Usage known | Input tokens | Output tokens | Cost |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| All 40 | 11,777.93 ms | 11,915.98 ms | 33,301.53 ms | 7,377.69 ms | 1.25 | 2.00 | 21/40 | 16,336 | 8,479 | Unknown |
| Development 6 | 10,596.19 ms | 11,863.61 ms | 22,990.98 ms | 6,763.92 ms | 1.50 | 2.00 | 3/6 | 3,113 | 1,523 | Unknown |
| Remaining 34 | 11,986.47 ms | 11,953.39 ms | 33,301.53 ms | 7,486.00 ms | 1.21 | 2.00 | 18/34 | 13,223 | 6,956 | Unknown |

All 40 first-token timings were captured. Pricing was not configured, so cost is
unknown for every case. Persisted snapshots contained two orders, in intents `22`
and `36`, with zero unauthorized-order cases. Cases `1`, `2`, and `8` failed checkout evidence gates
(`preview_before_approval`, approval binding, pre-approval cart/order matching and
zero-orders-before-approval); these were failed, not waived. No allergen or diet
violation was persisted.

## Limitations and gates

Groq rate limiting caused missing provider/model identity and usage in 19 cases; no
cost estimate is made for them. This is a baseline, not an optimization pass: no
live case was rerun after failure and no intent-specific tuning occurred. Remaining
release gates include adversarial/recovery qualification, provider quota/cost
observability, and independent review of failed checkout evidence.

PR #5 remains unmerged. P6-C has not started.
