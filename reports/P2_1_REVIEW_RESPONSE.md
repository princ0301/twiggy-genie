# P2.1 response to senior review

This response maps every P2.1 correction to the implemented foundation change.
No P3 commerce or Genie feature is included.

| ID | Root cause addressed | Resolution / changed files | Regression evidence and limitation |
|---|---|---|---|
| C01 | Auth lookup could leave a transaction open before a service write. | `backend/api.py` rolls back read-only dependency work; service methods own write transactions. | PostgreSQL acceptance profile/address and cleanup tests pass. |
| C02 | Credential channels were not sufficiently separated. | `backend/auth.py`, `backend/service.py`, `backend/api.py` enforce API vs MCP audience/scope and parent-bound child credentials. | Wrong-audience and MCP-token isolation tests pass; external human assurance remains a protocol limitation. |
| C03 | Request-size checks happened after parsing. | `BodyLimitMiddleware` in `backend/api.py` checks Content-Length and streamed bytes before JSON parsing. | Oversized auth/eval body tests pass. |
| C04 | MCP sync database work could block the event loop and principal context was implicit. | `backend/mcp_server.py` uses `anyio.to_thread.run_sync` and writes the principal to ASGI scope/state. | Official SDK initialize/tools-list test passes; no commerce tools exist yet. |
| C05 | Retention could be unbounded or use the wrong database credential. | `backend/service.py` uses seven-day expiry, bounded locked batches; `scripts/cleanup_eval_accounts.py` requires `RETENTION_DATABASE_URL`, dry-run or `--confirm`. | Expired-eval cleanup preserves member data and passes. |
| C06 | Process-local throttling was unsafe across replicas. | `backend/ratelimit.py` uses atomic PostgreSQL buckets; trusted proxy CIDRs are explicit settings. | Configuration and API tests pass; distributed load qualification remains deployment work. |
| C07 | Validation/exception paths could disclose implementation details. | `backend/api.py` sanitizes validation and unhandled errors, bounds request IDs and logs only safe error metadata. | Security regression tests pass. |
| C08 | Auth throttling did not tell clients when to retry. | Auth 429 responses now include `Retry-After`. | Covered by API response behavior; no hosted rate-limit load test was run. |
| C09 | Historical schema was mutable and lacked a forward hardening revision. | `alembic/versions/0001_foundation.py` is static immutable SQL; `0002_p21_hardening.py` is idempotent and forward-only for P2 databases. | Disposable upgrade/downgrade/re-upgrade passed; production migration history was not inspected. |
| C10 | Least-privilege roles were documented but not executable/tested. | `db/roles.sql` defines owner/migrator/runtime/worker/seed/retention grants and default privileges. | Local role test passed; Supabase role provisioning is intentionally pending deployment. |
| C11 | Destructive tests could target an unsafe database. | `backend/test_database_guard.py` requires `APP_ENV=test`, local host, `twiggy_test`, dedicated username and a DSN distinct from development. | Guard is exercised by PostgreSQL integration tests; production was not touched. |
| C12 | MCP tests relied on global application database state. | `backend/api.py`, `backend/db.py` and transport tests support injected engine/session factory from `TEST_DATABASE_URL`. | Official SDK transport test passes against isolated PostgreSQL. |
| C13 | Address selection accepted an untyped body. | `AddressSelectionRequest` in `backend/schemas.py` is used by `PUT /api/profile/address`. | OpenAPI/security tests pass. |
| C14 | Production configuration could permit unsafe defaults. | `backend/config.py` rejects wildcard origins, insecure cookies/TLS, unsafe JWT defaults and invalid proxy/SDK settings in staging/production. | Configuration regression tests pass; values still require deployment secrets. |
| C15 | Retention credential and operator intent were ambiguous. | Separate retention DSN, bounded cleanup, `--dry-run` and mandatory `--confirm` are documented and implemented. | Script checks are covered; no production cleanup was run. |
| C16 | Cross-owner and version invariants were incomplete. | `backend/models.py` and both migrations add composite owner FKs and checks for sessions, confirmations, orders, memory, challenges, quantities and versions. | ORM/migration compilation and PostgreSQL lifecycle tests pass. |
| C17 | Architectural settings were not all enforced at startup. | Settings validators enforce private schema `twiggy`, `/mcp`, stateless mode, SDK pin and distinct API/MCP audiences. | Ruff/mypy and settings security tests pass. |
| C18 | Concurrent identity issuance lacked acceptance coverage. | Signup uniqueness and evaluation token issuance are exercised concurrently in `tests/test_p21_postgres_acceptance.py`. | Both concurrency tests pass on disposable PostgreSQL. |
| C19 | Some numeric and identifier validation was permissive. | Strict finite coordinate, budget, request-ID and profile patch validation added in `backend/schemas.py` and `backend/api.py`. | Security/schema tests pass. |
| C20 | CI did not enforce the full P2.1 gate. | `.github/workflows/ci.yml` adds dedicated PostgreSQL DB/role setup, migration lifecycle, role check, coverage and tracked-secret scan. | Local equivalents pass; GitHub-hosted workflow result is not claimed until CI runs. |

## Review conclusion

The P2.1 repository gate is locally reproducible on isolated PostgreSQL and the
static checks pass. Production Supabase plan, verified-CA TLS, pooler mode,
backup/restore and role provisioning remain explicit deployment gates. P2.1 is
complete for review; the next authorized work is a separate P3 approval.
