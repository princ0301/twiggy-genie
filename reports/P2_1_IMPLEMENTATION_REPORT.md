# P2.1 implementation report

## Scope and outcome

P2.1 hardens the approved P2 foundation for security, transaction ownership,
database isolation and reproducible acceptance testing. The work is on branch
`p2.1-foundation-hardening` and stops before P3 commerce or Genie features.
Supabase PostgreSQL remains the production provider; local Docker PostgreSQL is
used for development and CI only.

## Changes delivered

- FastAPI request limits now reject oversized auth/evaluation bodies before JSON
  parsing. Validation and unhandled errors return sanitized envelopes, request
  IDs are bounded, and authentication throttles include `Retry-After`.
- Read-only principal lookup transactions are explicitly ended before service
  transactions begin. MCP authentication uses the injected session factory in a
  worker thread and propagates the authenticated principal to the ASGI scope.
- API and MCP credentials have separate audiences and scopes. Browser member
  sessions are API/profile credentials; explicit external or Genie child MCP
  credentials are parent-bound and revocable. No Supabase Auth was added.
- Rate limiting is PostgreSQL-backed and atomic. Evaluation cleanup uses the
  retention DSN, seven-day expiry, bounded `SKIP LOCKED` batches and dry-run /
  explicit-confirmation controls.
- The foundation migration is immutable historical SQL. `0002_p21_hardening`
  is a forward migration for existing P2 databases and adds the remaining
  audience, ownership and check constraints.
- `db/roles.sql` defines owner, migrator, runtime, worker, seed and retention
  roles with least-privilege grants. The application uses the private `twiggy`
  schema; frontend and model code have no database access.
- Tests support injected engines/session factories and a fail-closed disposable
  PostgreSQL guard. CI provisions a dedicated test database, runs migration
  upgrade/downgrade/re-upgrade, seeds it, runs the role check, coverage and a
  tracked-secret scan.

## Traceability

| Correction | Implementation and evidence |
|---|---|
| C01 | API dependency rollback before service transaction; acceptance tests cover profile/address and cleanup transactions. |
| C02 | Distinct API/MCP audiences, scopes and parent-bound child credentials; wrong-audience and revocation tests. |
| C03 | Pre-parse ASGI body limits for signup, login and evaluation token; oversized-body tests. |
| C04 | MCP sync database work runs in `anyio.to_thread`; principal is copied into ASGI scope; transport test uses the official SDK. |
| C05 | Seven-day cleanup, retention-only DSN, bounded batches and `SKIP LOCKED`; expired-eval/member-preservation test. |
| C06 | Shared PostgreSQL rate-limit buckets with atomic upsert; trusted proxy CIDR configuration. |
| C07 | Generic validation/exception responses and no raw exception logging; security regression tests. |
| C08 | Authentication 429 responses include `Retry-After`. |
| C09 | Immutable `0001` plus forward `0002` migration; fresh upgrade, downgrade and re-upgrade passed. |
| C10 | Role template, private schema and role permission regression test. |
| C11 | `validate_disposable_test_database` requires test environment, local host, `twiggy_test` database and dedicated credentials. |
| C12 | MCP and PostgreSQL tests inject an application engine/session factory from `TEST_DATABASE_URL`. |
| C13 | Address selection uses typed `AddressSelectionRequest` body validation. |
| C14 | Production/staging settings reject wildcard origins, insecure cookies/TLS and unsafe defaults. |
| C15 | Retention credentials are separate and cleanup supports dry-run plus explicit confirmation. |
| C16 | Model and migration checks/FKs cover ownership, versions, quantities, sessions and challenge/cart binding. |
| C17 | Configuration validators enforce schema, MCP path/stateless mode, SDK pin and audience separation. |
| C18 | Concurrent signup and evaluation issuance acceptance tests exercise unique identity and fresh-token behavior. |
| C19 | Strict Pydantic types/bounds reject non-finite coordinates, invalid budgets and malformed request IDs. |
| C20 | CI now runs isolated PostgreSQL integration, migration lifecycle, role checks, coverage and secret scanning. |

## Verification performed

| Check | Result |
|---|---|
| PostgreSQL-backed suite (all tests except separately provisioned role test) | **22 passed**, 1 Starlette deprecation warning; backend coverage **87%** (1,183 statements). |
| Role permission regression on disposable database | **1 passed**; runtime role can read catalogue data and cannot create schema objects. |
| `uv run ruff check backend tests scripts` | Passed. |
| `uv run mypy backend` | Passed; 12 source files. |
| Alembic upgrade → downgrade base → upgrade head | Passed on disposable local migration database. |
| Seed | Passed with 120 restaurants, 3,000 dishes and 7 allergens. |
| Web lint/typecheck/build | Passed. |
| Supabase read-only connectivity check | PostgreSQL 17 reachable; psycopg 3 reports TLS in use; configured pool size 5, max overflow 2 and timeout 30 seconds. |

The Supabase check performed only connection/version/TLS metadata reads. No
remote schema, data, role or infrastructure changes were made.

GitHub Actions: no run URL is available for this branch because the workflow
currently triggers on `main` pushes and pull requests; `gh run list` returned no
run after the branch push. The branch is ready for a pull request, which will
start the configured CI workflow.

## Remaining deployment gates

The current local `.env` uses a Supabase pooler with `sslmode=require`; this is
not evidence of production `verify-full` hostname/CA qualification. Before
deployment, set and verify the trusted CA, confirm the selected Supabase plan's
connection limits and pooler mode, inspect the migration history, apply role
grants through a reviewed release job, validate Data API exposure, and perform
an isolated backup/restore drill. CI has not been run on GitHub in this session,
so no workflow URL or hosted result is claimed. Full commerce, MCP commerce
tools, ordering agent and UI remain P3 scope.
