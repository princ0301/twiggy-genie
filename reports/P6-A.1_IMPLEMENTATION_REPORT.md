# P6-A.1 — Evaluation Validity Corrections

Status: implementation complete; PR #5 remains open and unmerged.

Implementation commit: `2c01dbf32840ad2bb54229dc8a2a6ffa77e27981`.
Hosted CI run: [51536461726](https://github.com/princ0301/twiggy-genie/actions/runs/51536461726) — passed (backend, frontend, hosted browser commerce smoke, and the P6-A.1 HTTP/MCP/PostgreSQL evaluator step).

## Scope and corrections

The evaluator now fails closed. A case can be `passed` only when the actual
browser agent executed the turn, the external MCP subject is distinct from the
first-party browser subject, MCP attempts and streamed chat events were
captured, the independent catalogue oracle accepted every recommended dish,
and read-only PostgreSQL inspection returned exact cart and order snapshots.
Search safety alone is never a task result.

The oracle is independent of production policy and derives authoritative
restaurant/dish IDs from the audited archive. It applies the profile budget,
explicit budget cap, diet/allergen intersection, requested dish text,
quantity, city/open state and ETA. Whole-cart budget and allergen assertions
are evaluated separately from candidate-card safety.

`evals/scenarios.py` provides the multi-turn plan and assertions for
clarification, edits, decline, normal/high-value approval and recovery. The
runner executes a decline branch before replaying an approval branch, records
the approval stage sequence, and reads the browser cart/orders independently.
The external MCP path is recorded under a separate subject and is not treated
as browser-agent completion.

The HTTP driver measures streamed first assistant-token latency, MCP call
attempts (including failures), retries, provider usage when emitted by the
deployment, and cost only when an explicit price schedule is configured.
Unknown usage/cost remains unknown. Raw and feasibility-aware success rates
are separate summary fields.

Adversarial and regression cases now have an executable transport dispatcher;
cases needing browser approval or independent sessions are explicitly blocked,
never passed by manifest metadata. The runner performs liveness/readiness and
read-only database verification before scheduled execution. Supabase hosts and
production-like database names are rejected, and all traces sanitize tokens,
nonces, cookies, email addresses and approval handles.

## Regression evidence

`tests/test_p6_evaluation.py` includes negative cases for irrelevant safe
searches, no agent execution, wrong quantities, unauthorized/foreign orders,
incorrect subject attribution, forged metadata and missing persisted evidence.
All are required to remain non-passing.

The deterministic runner remains infrastructure-only and always reports
`deterministic_infrastructure_only`; it cannot award commerce success. The
`--deterministic-http` mode drives the actual health, evaluation-token, MCP and
read-only PostgreSQL boundaries in an isolated deployment while still
refusing to claim agent success.

## Commands and results

Results below are from the local verification for this commit and are updated
with the hosted run URL after push:

```text
.venv\Scripts\ruff.exe check evals tests/test_p6_evaluation.py
.venv\Scripts\mypy.exe evals
python -m pytest -q tests/test_p6_evaluation.py --basetemp E:\twiggy-genie\.pytest-tmp-a1
```

Focused evaluator result: 13 passed.

Full local backend result: 86 passed, 25 skipped because no local
`TEST_DATABASE_URL`/`ROLE_TEST_DATABASE_URL` was configured. The skips are the
existing guarded PostgreSQL integration and restricted-role tests, not hidden
or suppressed evaluator cases. Ruff and mypy both passed. Frontend lint,
typecheck and production build all passed.

The deterministic all-intent run scheduled all 40 source records, attempted
all 40, produced 0 errors and 40 explicit
`deterministic_infrastructure_only` failures (0% raw and feasibility-aware
success), demonstrating that an unexecuted provider cannot pass.

Hosted CI result: backend migration verification, lint, mypy, full backend
tests without unexpected skips, restricted-role tests, frontend lint/typecheck/
build, browser acceptance, and the isolated P6-A.1 HTTP/MCP/PostgreSQL
evaluator all passed in run 51536461726. No destructive test is executed
against Supabase and no live-model/P6-B run is part of this change.

## Remaining blockers and limitations

- Live GPT-OSS-120B execution and billing reconciliation remain P6-B work.
- Browser acceptance requires `--browser` and an isolated deployment with a
  readable PostgreSQL URL; without it every case remains failed/errored rather
  than silently passing.
- Cases requiring controlled multi-session concurrency or public MCP Inspector
  qualification remain separate release gates.
- PR #5 is intentionally not merged; P6-B has not started.
