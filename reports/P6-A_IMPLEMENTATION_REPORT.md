# P6-A — Evaluation Infrastructure Implementation Report

Status: implemented on branch `p6-evaluation-hardening`, based on main
baseline `f6333101e3ba3225994a7e62ff8bd320f2330c15`. This phase does not run
live GPT/Groq qualification, optimize Genie, expose evaluator privileges or
start P6-B.

## Delivered infrastructure

| Requirement | Implementation | Evidence |
|---|---|---|
| All 40 source intents | `evals.dataset.load_dataset()` verifies the audited SHA-256, reads the archive without extraction, checks CSV/JSON parity and preserves exact `id`, `profile`, `text` and `expect` values. | `tests/test_p6_evaluation.py::test_dataset_runner_preserves_all_forty_source_records` |
| Independent oracle | `IndependentOracle` computes diet, allergen, open-restaurant, ETA, quantity and budget feasibility directly from immutable catalogue records. It does not import commerce policy. | `tests/test_p6_evaluation.py::test_independent_oracle_checks_raw_catalogue_without_backend_policy`; unsafe payload regression |
| Real execution driver | `evals.transport.EvaluationHTTPClient` issues bounded eval users, calls `/mcp` using authenticated JSON-RPC Streamable HTTP, optionally signs up isolated browser users, streams `/api/chat/turns` and drives browser approval routes. | HTTP/MCP/chat/approval methods; live mode is opt-in and requires an isolated base URL |
| Persisted-state evidence | `evals.persistence.inspect_subject()` uses a read-only PostgreSQL transaction and records cart, order, event, receipt, confirmation, conversation and turn counts. | No schema creation, seed, migration, deletion or Supabase operation is performed |
| Trace and metrics | Sanitized tool/HTTP/chat traces, retries, tool-call counts, first-token/latency fields, token usage, cost unknowns, failure categories and persisted state are emitted per case. | `evals.trace`, JSONL/summary writer |
| Denominator preservation | Every scheduled record produces a result, including `failed`, `errored`, `timed_out` and deterministic-infrastructure-only outcomes. | 40-case deterministic run below |
| Adversarial/regression suites | Separate case manifests cover dietary, budget, injection, concurrency, transport and recovery gates; deferred P4/P5 release gates are separate from source intents. | `evals/adversarial.py`, `evals/suites.py` |
| Deterministic verification | The deterministic provider is explicitly marked infrastructure-only and can never claim live agent success. | `tests/test_p6_evaluation.py::test_deterministic_provider_is_not_reported_as_live_success` |

## Safety boundaries

The runner refuses Supabase hosts, requires `--allow-remote` for non-local
deployments, and only uses public authentication/MCP/chat contracts. Evaluation
users are bounded by the existing retention policy. PostgreSQL inspection is
read-only. Credentials, bearer values, confirmation IDs and acknowledgments are
redacted before persistence. No destructive tests were run against Supabase.

## Exact verification commands and results

```text
python scripts/audit_dataset.py
  succeeded; audited SHA-256 c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f

python -m ruff check backend evals tests
  All checks passed!

python -m mypy backend evals
  Success: no issues found in 26 source files

python -m pytest -q --basetemp .pytest-tmp-full
  81 passed, 25 skipped, 2 warnings in 14.52s

pnpm --dir apps/web lint
  passed
pnpm --dir apps/web typecheck
  passed
pnpm --dir apps/web build
  passed; static / and /_not-found generated

python -m evals.run --deterministic --all --seed 42 --output-dir <temporary-dir>
  scheduled=40, attempted=40, passed=0, failed=40, errored=0, timed_out=0
  failure category for all 40: deterministic_infrastructure_only
```

The deterministic zero-success result is intentional: it proves accounting
and infrastructure only and is not a live-model score. Local PostgreSQL and
restricted-role tests were skipped because no local test database was
configured; hosted CI is the required PostgreSQL evidence.

## Reproduction

```powershell
uv run python -m evals.run --deterministic --all --seed 42 --output-dir artifacts/evals

# isolated live deployment only; never point this at Supabase or production
uv run python -m evals.run --base-url http://127.0.0.1:8000 --all --seed 42 `
  --browser --database-url $env:EVAL_DATABASE_URL --output-dir artifacts/evals
```

Each run writes a manifest, sanitized per-case JSONL and aggregate summary.
The manifest records commit, dataset checksum, model/provider, prompt hash,
seed, timeout, concurrency, address fixture and clock. Live provider usage and
cost remain unknown unless the provider reports them; unknown is never treated
as zero.

## Remaining blockers

- P6-B live GPT-OSS-120B/Groq qualification for all 40 cases has not run.
- Public HTTPS MCP Inspector, complete high-value SDK, cross-user isolation,
  cursor/error-contract, SSE recovery, mobile checkout and production database
  qualification remain release gates.
- Hosted PostgreSQL execution of the new evaluator's live path is required
  before publishing agent success metrics.

Hosted CI: [run 51533009908](https://github.com/princ0301/twiggy-genie/actions/runs/51533009908)
passed backend, restricted-role, frontend and hosted browser checks for
implementation commit `43bff193a1a947fb630cf4140fdc7455b956477a`. This report
update is documentation-only; no merge is authorized by this phase.
