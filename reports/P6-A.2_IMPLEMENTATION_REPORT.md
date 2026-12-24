# P6-A.2 — Evaluator Correctness Gate

Status: implementation complete; PR #5 remains open and unmerged.

## Corrections

1. External MCP calls are tagged as `channel=external` and are never used as
   recommendation evidence. The evaluator scores only first-party Genie SSE
   events (`preview_ready`, `cart_update`, and actual `tool_call_start`/
   `tool_result` events) plus the browser subject's persisted cart and orders.
2. Every observed dish ID is resolved against the audited JSON archive. The
   oracle checks exact relevance, authoritative diet/allergens, quantity,
   budget multiplication, spice, ETA, city and open-restaurant eligibility.
   Unknown IDs and spoofed dish metadata fail.
3. Browser approval evidence is derived from the challenge nonce actually sent
   to the commit endpoint; no `nonce_bound=True` is fabricated by the runner.
   Read-only snapshots are captured before approval, after decline, and after
   valid placement. Required cases assert zero orders before/after decline,
   exactly one order after valid placement, and order/cart dish identity.
4. `judge_case` returns independent `raw_pass` and
   `feasibility_aware_pass` values. The case status uses the feasibility-aware
   result while both metrics remain in JSONL and summary output.
5. Adversarial and regression dispatch no longer treats `/health/live` as a
   qualification. Unsupported scenarios are explicit `BLOCKED` results with
   no PASS path.
6. `--deterministic-http` now requires `GENIE_PROVIDER=deterministic`,
   `--browser`, an isolated database, and matching target database identity.
   Provider identities are read from persisted Genie checkpoints. Agent tool
   attempts and provider usage are aggregated across all turns; external MCP
   calls are reported separately.

## Regression evidence

The evaluator tests include negative cases for external-search substitution,
unknown/irrelevant dish IDs, incorrect quantities, unauthorized/foreign
orders, forged approval metadata, missing persisted evidence, health-only
adversarial qualification, and deterministic-mode identity/execution guards.

Focused local result: **19 passed**.

Full local checks before hosted CI:

```text
.venv\Scripts\ruff.exe check backend evals tests
.venv\Scripts\mypy.exe backend evals
.venv\Scripts\python.exe -m pytest -q
pnpm --dir apps/web lint
pnpm --dir apps/web typecheck
pnpm --dir apps/web build
```

The full local suite remains dependent on the repository's guarded PostgreSQL
environment. Hosted CI provisions isolated PostgreSQL, runs migrations,
restricted-role tests and frontend/browser checks, then executes all 40 cases
through actual HTTP/MCP/browser/PostgreSQL paths with the deterministic
provider. No destructive test targets Supabase and no live-model/P6-B run is
performed.

## Remaining limitations

- The deterministic provider is infrastructure evidence, not live-model
  quality evidence; GPT/Groq qualification remains P6-B.
- Public MCP Inspector, cross-user qualification and controlled multi-session
  release gates remain separate scheduled suites.
- Cases that cannot be driven through the required path are reported BLOCKED,
  never converted to PASS by health or catalogue availability.

Hosted CI URL and final commit SHA are appended after push.
