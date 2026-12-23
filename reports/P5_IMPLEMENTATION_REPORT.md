# P5 — Native Genie Agent and Web Application

Status: implementation complete on `p5-genie-agent-web`; hosted CI passed and
the branch is awaiting senior review. Commit: `aee55b1`. Pull request:
https://github.com/princ0301/twiggy-genie/pull/4. Hosted CI:
https://github.com/princ0301/twiggy-genie/actions/runs/51350929359.

## Delivered

- `backend/genie_agent.py`: typed, bounded LangGraph (`extract → act → finalize`)
  with deterministic CI provider and an OpenAI-compatible production provider.
  Provider keys are server-only, provider output is bounded JSON, and missing
  production configuration produces a recoverable configuration error.
- Official `mcp.client.streamable_http.streamable_http_client` and
  `ClientSession` are used for every commerce operation. Graph code does not
  import commerce mutation functions.
- Owner-scoped `Conversation`/`Turn` checkpoints, request-id deduplication,
  persisted sanitized event traces and replayable SSE routes.
- `GenieApproval` plus migration `0005_p5_genie` (after the approved P4 head): browser-only normal/high
  approval bound to confirmation, cart/profile/address versions and browser
  session. Delegated placement remains denied without the matching records.
- `/api/genie/threads` routes, CSRF checks, safe typed/versioned SSE events and
  a responsive Next.js authentication, chat, visible tool trace, cart and
  checkout approval interface.
- `.env.example`, architecture, API, security, database and implementation
  documentation updates.

## Local verification

Commands actually run:

```text
uv sync --frozen                         (uv 0.9.16, resolved 92 packages)
uv run ruff check backend scripts tests  → All checks passed
uv run mypy backend                      → Success: no issues found in 16 source files
uv run pytest -q                         → 66 passed, 19 skipped (guarded PostgreSQL tests; no TEST_DATABASE_URL locally)
uv run pytest -q tests/test_p5_agent.py → 2 passed
```

The local machine has no Node executable, so frontend lint, typecheck and build
were not fabricated as local passes; hosted CI passed those three jobs. The
repository includes a Playwright spec, but the current hosted workflow does
not provision a live seeded backend/browser job, so Playwright commerce evidence
remains open. No Supabase connection or destructive operation was used.

## Known limitations and next gate

The deterministic provider is intentionally limited to CI/local extraction;
production requires an approved OpenAI-compatible endpoint and credentials.
Live-provider traces, real PostgreSQL concurrency evidence for the new approval
table, full Playwright commerce flows and public HTTPS qualification must be
collected by CI/reviewer. PR and hosted CI URLs are intentionally left blank
until a reviewer authorizes live provider credentials and deployment.
