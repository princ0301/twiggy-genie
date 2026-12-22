# P2.2 implementation report

## Scope

P2.2 is a focused corrective patch on top of P2.1. It does not implement P3
commerce, production MCP tools, Genie ordering, or other out-of-scope features.
All destructive database verification was confined to the disposable local
`twiggy_test` PostgreSQL database. No Supabase schema, data, migration or role
changes were made.

## Finding-by-finding resolution matrix

| Finding | Resolution | Changed files | Verification |
|---|---|---|---|
| 1. Disposable guard coverage | Added a no-connection DSN guard and guarded engine helper. MCP transport, PostgreSQL integration, acceptance, role tests, Alembic test mode and CLI seed test mode invoke it before connection/seed/schema create/drop. Unsafe remote DSNs and query-parameter identity overrides regression-test that `create_engine` is never called. | `backend/test_database_guard.py`, `scripts/verify_disposable_database.py`, `alembic/env.py`, `backend/seed.py`, `tests/test_mcp_transport.py`, `tests/test_postgres_integration.py`, `tests/test_p21_postgres_acceptance.py`, `tests/test_role_permissions.py`, `tests/test_p21_security.py` | Guard and identity-override tests passed; hosted backend suite passed with 33 tests. |
| 2. Migration downgrade dependency order | P2.2 downgrade now removes preference-memory and action-challenge dependencies before orders/carts. CI and local commands cover fresh install, upgrade to the preserved P2 `0001_foundation` revision, upgrade to head, downgrade to `0001`, downgrade to base and re-upgrade. | `alembic/versions/0001_foundation.py`, `alembic/versions/0002_p21_hardening.py`, `.github/workflows/ci.yml` | Local guarded lifecycle passed, including seed after re-upgrade. No Supabase migration test was run. |
| 3. Parent-session validity | MCP child issuance locks and validates the parent session, rejects revoked/expired/disabled parents, caps child expiry at parent expiry, and token decoding rejects children after parent revocation/expiry. Parent locking makes issuance/logout ordering deterministic. | `backend/auth.py`, `backend/service.py`, `tests/test_p21_postgres_acceptance.py` | Child expiry and actual child-token revocation tests passed. |
| 4. MCP host policy | Added independent `MCP_ALLOWED_HOSTS`; SDK DNS-rebinding protection uses only this backend-host allowlist, while CORS continues to use `ALLOWED_ORIGINS`. | `backend/config.py`, `backend/mcp_server.py`, `.env.example`, `README.md`, `docs/MCP_CONTRACT.md`, `tests/test_mcp_transport.py` | Official SDK transport passed using `api.example.test` backend host and `frontend.example.test` Origin. |
| 5. Database privileges | Removed global `public` schema modification. Runtime catalogue tables are SELECT-only; user tables receive only service DML. Worker, seed and retention grants remain scoped, and default privileges revoke catalogue writes. | `db/roles.sql`, `docs/DATABASE_SCHEMA.md`, `docs/SECURITY.md`, `tests/test_role_permissions.py`, `tests/test_roles_template.py` | Restricted role test passed for catalogue SELECT, catalogue INSERT denial and DDL denial. |
| 6. Trusted proxies | Forwarded addresses are parsed as IPs, malformed/ambiguous chains fall back to the peer, and only a configured trusted proxy may supply a valid client identity. | `backend/api.py`, `tests/test_p21_security.py` | Valid, malformed and ambiguous forwarded-IP regression tests passed. |
| 7. Errors and body limits | OpenAPI now documents the common `ProblemResponse` envelope for 401/403/409/413/422/429. Actual FastAPI `HTTPException` responses now use that envelope while preserving headers such as `WWW-Authenticate` and `Retry-After`. Body middleware buffers only bounded request bytes and rejects both Content-Length and chunked overflow before FastAPI parsing. | `backend/api.py`, `docs/API_CONTRACT.md`, `tests/test_p21_security.py` | OpenAPI, HTTPException/header, Content-Length and streamed-body tests passed. |
| 8. Hosted CI / PR | CI now guards each destructive migration target, tests the preserved P2 revision path, runs role permissions, PostgreSQL integration, coverage, lint, typing, secret scan, frontend lint, typecheck and build. A PR into `main` is open and remains unmerged pending senior approval. | `.github/workflows/ci.yml` | Hosted CI run 7 completed successfully; frontend and backend jobs passed, including the restricted-role job. |

## Exact verification commands and actual results

```text
uv run ruff check backend tests scripts                    PASS
uv run mypy backend                                         PASS (12 files)
uv run pytest -q tests/test_p21_security.py tests/test_config.py \
  tests/test_roles_template.py                              PASS (14 passed, 1 warning)
uv run pytest --cov=backend --cov-report=term-missing -q \
  --ignore=tests/test_role_permissions.py                   PASS (28 passed, 1 warning, 88% coverage)
uv run pytest -q tests/test_role_permissions.py             PASS (1 passed)
pnpm --dir apps/web lint                                    PASS
pnpm --dir apps/web typecheck                              PASS
pnpm --dir apps/web build                                  PASS
```

Final review-correction hosted result: 33 backend tests passed with 87%
coverage, and the frontend lint, typecheck and build steps passed. The coverage
percentage changed from the prior run because this patch adds guard and
HTTPException regression branches.

Guarded local migration sequence:

```text
uv run python -m scripts.verify_disposable_database
uv run alembic downgrade base
uv run alembic upgrade 0001_foundation
uv run alembic upgrade head
uv run alembic downgrade 0001_foundation
uv run alembic upgrade head
uv run python -m backend.seed
```

Result: all commands passed against local `twiggy_test`; seed reported 120
restaurants, 3,000 dishes and 7 allergens. The guard printed only the local
host/database identity and never exposed credentials.

## GitHub evidence

- Branch: `p2.2-corrective-hardening`
- Implementation commit SHA: `ac9f88ab971b8dde96d7ba0828a0f91e447c8e60`
- Pull request: [#1 — P2.2 corrective hardening into `main`](https://github.com/princ0301/twiggy-genie/pull/1)
- GitHub Actions run: [CI run 7 — successful](https://github.com/princ0301/twiggy-genie/actions/runs/51042367010)

The report metadata update is committed after this verified implementation
run. The pull request remains open and unmerged for senior review.

## Remaining deployment limitations

Supabase production remains untouched. Production still requires verified
`sslmode=verify-full` with a trusted CA, plan/connection-limit qualification,
role provisioning through a reviewed release process, Data API exposure review,
pooler compatibility verification, and an isolated backup/restore drill. The
role test is local disposable evidence, not Supabase qualification. P2.2 does
not claim deployed MCP commerce tools, full ordering behavior, or P3 approval.
