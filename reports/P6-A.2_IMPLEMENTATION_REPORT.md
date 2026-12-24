# P6-A.2 — Evaluator Correctness Gate

Status: implementation complete; PR #5 remains open and unmerged.

Final implementation commit before this evidence update: `f47d2ee8b86b607a28d26758ea50463df130c452`.
Hosted CI: [run 51541906661](https://github.com/princ0301/twiggy-genie/actions/runs/51541906661) — passed.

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

## Hosted deterministic evidence

Run 51541906661 scheduled and attempted all 40 source intents with 0 errors
and 0 timeouts through actual HTTP, Streamable HTTP MCP, browser chat/approval
and read-only PostgreSQL inspection. It reported 40 failed-closed cases: 19
`oracle_assertion` and 21 `provider_identity_unobservable`; raw and
feasibility-aware success were both 0.0. This is intentional evidence that
missing provider identity or behavioral assertions cannot pass. Mean agent
tool attempts were 0.65 per scheduled case, mean external baseline calls were
3.0, and mean wall latency was 786.3 ms (p95 1,117.0 ms). Usage/cost were
unknown for all cases because the deterministic provider did not emit billable
usage fields; they were not reported as zero.
