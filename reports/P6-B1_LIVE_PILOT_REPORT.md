# P6-B1 — Limited Live Groq Pilot

Status: **Executed on an isolated local deployment; partial live result recorded.**

## Scope

The pilot was scheduled for original dataset intent IDs `1, 3, 4, 5, 6 and 11`,
using their unchanged source wording and profiles. The runner was aligned with
the qualified genuine checkout path before execution:

- browser users now receive an isolated address created and selected through the
  authenticated address API;
- checkout-required cases explicitly send a `checkout` chat turn when the first
  turn does not produce `preview_ready`;
- decline and fresh-preview branches retain the same browser subject, cart and
  conversation rather than creating a replacement account;
- persisted evidence records provider and model identities, while turn events
  expose provider input/output tokens, retries and latency;
- live mode requires `GENIE_PROVIDER=openai_compatible`, a configured
  `GENIE_API_KEY`, browser execution and an isolated database; deterministic mode
  cannot satisfy this pilot.

## Previously blocked run

The first scheduled attempt was blocked at isolated-deployment preflight. That
evidence is preserved unchanged:

```text
.venv\Scripts\python.exe -m evals.run \
  --base-url http://127.0.0.1:8000 \
  --database-url $EVAL_DATABASE_URL \
  --intent-ids 1 3 4 5 6 11 \
  --browser --record-blocked \
  --output-dir artifacts/p6-b1-live-pilot \
  --model openai/gpt-oss-120b
```

The required isolated backend/PostgreSQL deployment was unavailable:

```text
scheduled: 6
attempted: 6
passed: 0
failed: 0
errored: 6
failure_categories: {"infrastructure": 6}
tool calls: 0
token usage: unknown for all six cases
cost: unknown for all six cases
blocker: All connection attempts failed
```

The runner stopped at health/database preflight. It did not contact Groq, did
not issue evaluation tokens, did not mutate a cart or order, and did not retry
cases until success. Therefore no provider identity, latency, token, cost or
agent-quality conclusion is reported.

## Evidence

- [JSONL case evidence](../artifacts/p6-b1-live-pilot/run-20261224T102433Z-7bc3be73.jsonl)
- [Run manifest](../artifacts/p6-b1-live-pilot/run-20261224T102433Z-7bc3be73.manifest.json)
- [Aggregate summary](../artifacts/p6-b1-live-pilot/run-20261224T102433Z-7bc3be73.summary.json)

Each row preserves the exact intent ID, wording and profile and is marked
`status=errored`, `failure_category=infrastructure`, with a
`LIVE_PILOT_BLOCKED` failure. These are blocked-run records, not fabricated
successes and not deterministic-agent results.

## Isolated execution and actual result

An isolated Docker PostgreSQL 16 instance was created on host port `55432`.
The `twiggy_test` database was owned by the dedicated `twiggy_test` role,
migrated through revision `0007_p522_execution_fencing`, and seeded with 120
restaurants, 3,000 dishes and 7 allergens. The FastAPI process used that
database only, with `GENIE_PROVIDER=openai_compatible`, model
`openai/gpt-oss-120b`, and the existing server-side Groq key. Health/readiness,
authenticated MCP, and unauthenticated MCP rejection were verified before the
pilot. No Supabase connection was used.

The exact six original records were executed once each, without silent retries:

```text
.venv\Scripts\python.exe -m evals.run \
  --base-url http://127.0.0.1:8000 \
  --database-url postgresql+psycopg://twiggy_test:[REDACTED]@127.0.0.1:55432/twiggy_test \
  --intent-ids 1 3 4 5 6 11 \
  --browser --output-dir artifacts/p6-b1-live-pilot-execution \
  --model openai/gpt-oss-120b

run: artifacts/p6-b1-live-pilot-execution/run-20261224T105338Z-d2bb977c.jsonl
scheduled/attempted: 6/6
passed: 1 (intent 3)
failed: 5 (intents 1, 4, 5, 6, 11)
failure categories: agent=4, dataset_infeasibility=1
raw and feasibility-aware success: 1/6 (16.67%)
mean/p50/p95 latency: 4818.89 / 4253.19 / 10790.98 ms
mean agent tool calls: 2.17; mean external MCP calls: 2.0
token usage: recorded for all six (aggregate cost unknown; no price was supplied)
```

The runner asserted the inspected browser subject, isolated database name,
provider/model identity, sanitized traces and persisted cart/order snapshots.
The five failures are reported as observed; they are not converted to passes.
The run's manifest records commit `d2bb977ce3030d59e4d9c91c20ac8889c30f7f29`,
the source commit from which this execution was launched.

Evidence from the execution:

- [JSONL case evidence](../artifacts/p6-b1-live-pilot-execution/run-20261224T105338Z-d2bb977c.jsonl)
- [Run manifest](../artifacts/p6-b1-live-pilot-execution/run-20261224T105338Z-d2bb977c.manifest.json)
- [Aggregate summary](../artifacts/p6-b1-live-pilot-execution/run-20261224T105338Z-d2bb977c.summary.json)

The approval trigger was corrected before this run: after a decline, browser
approval is attempted only when the same conversation emits a fresh valid
preview, rather than relying on any historical preview event.

## Verification

Local quality gates after the runner changes:

```text
Ruff: All checks passed
mypy backend evals: Success (28 source files)
pytest: 94 passed, 25 guarded skips
```

The guarded skips are the existing PostgreSQL/MCP integration tests that require
`TEST_DATABASE_URL` or `ROLE_TEST_DATABASE_URL`; no destructive Supabase test
was run.

## Remaining limitations

The pilot is not a quality claim for the full dataset. Four cases failed agent
behavior assertions and one was classified as dataset infeasibility; the exact
assertion failures remain in the JSONL. Cost is unknown because no approved
Groq price table was configured. The full 40-intent benchmark remains
unstarted. No Supabase destructive test was run, and PR #5 remains unmerged.
