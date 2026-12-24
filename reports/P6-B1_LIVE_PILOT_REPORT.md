# P6-B1 — Limited Live Groq Pilot

Status: **BLOCKED at isolated-deployment preflight; no live-model result is claimed.**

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

## Execution command and actual result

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

- [JSONL case evidence](/E:/twiggy-genie/artifacts/p6-b1-live-pilot/run-20261224T102433Z-7bc3be73.jsonl)
- [Run manifest](/E:/twiggy-genie/artifacts/p6-b1-live-pilot/run-20261224T102433Z-7bc3be73.manifest.json)
- [Aggregate summary](/E:/twiggy-genie/artifacts/p6-b1-live-pilot/run-20261224T102433Z-7bc3be73.summary.json)

Each row preserves the exact intent ID, wording and profile and is marked
`status=errored`, `failure_category=infrastructure`, with a
`LIVE_PILOT_BLOCKED` failure. These are blocked-run records, not fabricated
successes and not deterministic-agent results.

## Verification

Local quality gates after the runner changes:

```text
Ruff: All checks passed
mypy backend evals: Success (28 source files)
pytest: 93 passed, 25 guarded skips
```

The guarded skips are the existing PostgreSQL/MCP integration tests that require
`TEST_DATABASE_URL` or `ROLE_TEST_DATABASE_URL`; no destructive Supabase test
was run.

## Next unblock condition

Provide a running isolated evaluation deployment with seeded PostgreSQL,
authenticated chat/MCP endpoints and the server-side Groq key available to that
deployment. Re-run the exact six-ID command without `--record-blocked`; only
then can live GPT-OSS-120B evidence be published. The full 40-intent benchmark
remains unstarted.
