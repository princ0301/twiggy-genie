# P3 Commerce Engine implementation report

## Scope and boundary

P3 was implemented from approved `main` commit `cc11453988fbf15285b54ab1e2c0f6217f22a143` on branch `p3-commerce-engine`.
The shared commerce service, deterministic policy, REST adapters, approvals,
order lifecycle worker and order-event replay are included. Production MCP
commerce tool registration, LangGraph/Genie, voice, group orders and bonus
features remain P4/P5 scope and were not implemented.

No destructive operation, migration experiment or reset was run against
Supabase. Migration validation was offline and all destructive PostgreSQL
fixtures remain guarded for local `twiggy_test` only.

## Delivered

- `backend/commerce.py`: authoritative policy, search, cart, preview,
  challenge/approval, placement, cancellation and owner-scoped order services.
- `backend/worker.py`: bounded lifecycle simulator using PostgreSQL row locks
  and sequenced events.
- P3 REST routes for catalogue, `search-dishes`, cart, revisions, approvals,
  preview, placement, history, cancellation and SSE replay.
- Strict Pydantic wire models for filters, constraints, cart, preview, orders,
  challenge and approval requests.
- Alembic `0003_p3_commerce` for approval actions and challenge bindings;
  released historical migrations were not edited.
- Runtime/worker/retention role grants for approval and preference-memory data.
- Pure policy regressions and updated architecture/README documentation.

## Verification performed

```text
uv run ruff format backend/api.py backend/commerce.py backend/worker.py backend/schemas.py tests/test_p3_policy.py
uv run ruff check backend scripts tests                         PASS
uv run mypy backend                                               PASS (14 source files)
uv run pytest -q tests/test_p3_policy.py tests/test_p21_security.py tests/test_config.py tests/test_roles_template.py
                                                                  PASS (25 passed, 4 warnings)
APP_ENV=test ... uv run alembic upgrade head --sql               PASS (0001 -> 0002 -> 0003 generated)
```

The offline migration command intentionally did not connect to a database. A
full PostgreSQL acceptance run is delegated to the guarded GitHub-hosted CI
service database after push. Supabase was not used.

## Known limitations before senior review

- MCP commerce tools remain intentionally unregistered until P4.
- Genie/LangGraph and frontend commerce screens remain intentionally deferred.
- The worker's simulator clock is injectable through `process_due_orders`; a
  deployment still needs a supervised process and operational scheduling.
- The local environment did not provide an isolated PostgreSQL service during
  this edit, so local destructive integration tests were not run.
- Supabase plan, pooler, TLS, backup/restore and role qualification remain
  deployment gates described in `docs/DATABASE_SCHEMA.md`.

The branch is ready for hosted acceptance and senior P3 review. It must not be
merged until the P3 pull request receives approval.
