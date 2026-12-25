# P6-A evaluation infrastructure

`evals` is a harness, not application policy. It reads the audited archive
without extraction, preserves the exact 40 intent texts/profiles, computes
expected feasible sets from immutable catalogue records, and calls only the
public HTTP/MCP contracts.

## Deterministic infrastructure check

```powershell
uv run python -m evals.run --deterministic --all --seed 42 --output-dir artifacts/evals
uv run pytest tests/test_p6_evaluation.py -q --basetemp .pytest-tmp-eval
```

Deterministic output is explicitly marked
`deterministic_infrastructure_only`; its zero task success is not a live-agent
measurement. It verifies that all 40 cases remain in the denominator, traces
are redacted, JSONL/manifest/summary files are reproducible, and safety guards
reject remote/Supabase endpoints by default.

## Isolated live run

Use an isolated evaluation deployment and disposable database only:

```powershell
uv run python -m evals.run --base-url http://127.0.0.1:8000 --all --seed 42 `
  --output-dir artifacts/evals --browser --database-url $env:EVAL_DATABASE_URL
```

The runner creates one bounded `/api/eval/token` user per case, drives real
Streamable HTTP MCP calls, and optionally creates a separate ordinary member
for authenticated chat and browser approval. `--allow-remote` is required for
non-local URLs and the runner refuses hosts containing `supabase`; no schema
creation, deletion, seed, migration or destructive operation is performed.
PostgreSQL evidence uses a read-only transaction. Credentials, confirmation
handles and acknowledgments are redacted before JSONL persistence.

Each run emits a manifest, one JSON object per scheduled case, and an aggregate
summary. `passed`, `failed`, `errored`, and `timed_out` are separate; unknown
token usage/cost remains unknown rather than zero. Adversarial and regression
case definitions are in `evals/adversarial.py` and `evals/suites.py`, with
separate denominators from the source intents. Live GPT/Groq qualification is
not run by P6-A and remains the P6-B gate.

Summaries are generated from the JSONL case records by one aggregation path. The
summary includes orthogonal dimensions for request feasibility, behavioral
failure, safety violations, provider failure and evaluator validity; a provider
outage is never relabeled as an agent success. Candidate rows returned by search
tools are transport evidence only. Recommendation evidence comes from first-party
assistant recommendation, preview or cart-mutation events.

A live run uses `NVIDIA_API_KEY` and `NVIDIA_MODEL` when `GENIE_API_BASE_URL` is
the NVIDIA Build host, and `GENIE_API_KEY` otherwise. Missing rate-limit headers
mean quota is *unobservable*, not unlimited. A full live run (`--all`) therefore
requires `EVAL_PROVIDER_RPM_LIMIT` and `EVAL_PROVIDER_QUOTA_SOURCE`, which state
the account's limit and where it was read; the runner paces requests below it
and records both in the manifest as declared, not observed.

When no limit can be found, an operator can accept that risk in writing with
`--accept-unverified-quota "<reason>"` or `EVAL_PROVIDER_ACCEPT_UNVERIFIED_QUOTA`.
The manifest records the reason and still reports quota as unobservable. Requests
are paced for at most 20 per minute, which is our own cautious setting and not a
provider limit. Retries stay bounded, an HTTP 429 starts a cooldown, and three
rate-limited turns in a row stop the run.

Each manifest names the evaluator version used to score it. `p6-c4c.1` is current;
`p6-c4c`, `p6-c4a5`, `p6-c4a4` and `p6-b2` reproduce earlier scores. Do not compare pass rates across
versions without rescoring:

    python -m evals.rescore <run.jsonl> --rules p6-c4c.1 --output <new-file.json>

Since `p6-c4c`, a cart line is required only when the user ordered or gave a quantity.
If they only described food and something suitable exists, the agent must show a
verified dish and must not add anything to the cart.

Since `p6-c4c.1`, a case that needs a clarifying question is graded to the end. The
scripted user names one exact dish, and may ask for two. The final cart must hold that
dish in that quantity and nothing else. If no quantity was given, showing the dish with
an empty cart is also accepted.

A recorded case is rescored only if replaying it reproduces its original judgment.
Otherwise it is reported as unobservable. Recorded files are never modified.

Provider scheduling is quota-aware. Set `EVAL_PROVIDER_DAILY_REQUEST_LIMIT` and
`EVAL_PROVIDER_DAILY_TOKEN_LIMIT` when a provider schedule is known; set
`EVAL_PROVIDER_MAX_RETRIES` and `EVAL_PROVIDER_MAX_SLEEP_SECONDS` to bound retry
work. HTTP 429 and provider reset headers are recorded and classified as provider
failure when the bounded retry budget is exhausted. Set
`EVAL_INPUT_PRICE_PER_1K`, `EVAL_OUTPUT_PRICE_PER_1K` and `EVAL_PRICE_CURRENCY`
only from a documented provider price schedule. If they are unset, cost remains
explicitly unknown.

For evaluator-correctness qualification, use `--deterministic-http --browser`
with `GENIE_PROVIDER=deterministic` and an isolated `EVAL_DATABASE_URL`. The
runner verifies database identity before execution. External MCP searches are
transport baselines only; PASS is scored from first-party Genie stream events
and independently inspected cart/order snapshots. A health check, external
search, or manifest declaration cannot qualify a scenario.
