# Twiggy Genie

P3 adds the shared deterministic commerce engine: catalogue discovery, policy
checks, versioned carts, transactional previews and orders, approval records,
cancellation, lifecycle simulation and REST/SSE adapters. Genie ordering and
production MCP commerce tool registration remain later phases.

P3.1 adds canonical preview verification, durable encrypted confirmation
recovery, browser CSRF coverage for every commerce mutation, immutable order
timing snapshots and PostgreSQL acceptance coverage for stale previews,
high-value browser approval and lifecycle catch-up.

## Local setup

Requirements are Python 3.12+, uv, Node 22+, pnpm 10.6+, and Docker Desktop
for PostgreSQL integration tests. Copy `.env.example` to `.env` and use only
local development values. Production secrets belong in the deployment secret
manager.

```powershell
uv sync
pnpm --dir apps/web install --frozen-lockfile
docker compose up -d postgres
$localDsn = "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev"
$env:DATABASE_URL = $localDsn
$env:WORKER_DATABASE_URL = $localDsn
$env:MIGRATION_DATABASE_URL = $localDsn
$env:SEED_DATABASE_URL = $localDsn
$env:PGSSLMODE = "disable"
$env:PGSSLROOTCERT = ""
uv run alembic upgrade head
uv run python -m backend.seed
uv run uvicorn main:app --reload
pnpm --dir apps/web dev
```

Run the lifecycle simulator separately when local order transitions are needed:

```powershell
uv run python -m backend.worker --poll-seconds 1
```

The explicit role-specific overrides matter when `.env` contains Supabase
production URLs. They keep local migration and seeding on Docker PostgreSQL.

The application tables are in the private `twiggy` schema. Supabase is the
approved production PostgreSQL provider. Local development and CI use isolated
Docker PostgreSQL databases. Migrations use `MIGRATION_DATABASE_URL` when set,
and seeding uses `SEED_DATABASE_URL` when set.

## Verification

```powershell
uv run ruff check backend scripts tests
uv run mypy backend
uv run pytest -q
uv run alembic upgrade head
uv run python scripts/audit_dataset.py
pnpm --dir apps/web lint
pnpm --dir apps/web typecheck
pnpm --dir apps/web build
```

PostgreSQL integration tests require `TEST_DATABASE_URL` and run only against a
disposable database. They are intentionally not replaced with SQLite tests.
Every destructive fixture, seed, migration and cleanup operation invokes the
fail-closed disposable-target guard before opening a connection. The guard
requires `APP_ENV=test`, local/isolated PostgreSQL, database `twiggy_test`,
dedicated `twiggy_test` credentials and a DSN distinct from development.
For the Compose database, create the isolated test database first:

```powershell
docker compose exec postgres psql -U twiggy -d twiggy_dev -c "CREATE DATABASE twiggy_test;"
$env:TEST_DATABASE_URL = "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_test"
uv run pytest -q
```

## API and MCP smoke checks

The liveness endpoint is `GET /health/live` and readiness is `GET /health/ready`.
Create a fresh evaluation principal with `POST /api/eval/token` using the
profile object from `docs/API_CONTRACT.md`. The response is exactly
`{"token":"..."}` and the bearer is usable at `/mcp`.

Browser signup/login tokens are API/profile-scoped and are not accepted by the
MCP transport. An authenticated member may explicitly request a child MCP
credential with `POST /api/auth/mcp-token` and body `{"channel":"external"}`
or `{"channel":"genie"}`. Child credentials carry only the `mcp` scope,
inherit the parent expiry boundary, and are revoked when the parent session is
revoked. They cannot call profile mutation endpoints.

`MCP_ALLOWED_HOSTS` is an explicit backend-host allowlist for the SDK's
DNS-rebinding protection and is independent of browser `ALLOWED_ORIGINS`.
Include the deployed API hostname (and an explicit port pattern if required),
not the frontend hostname as a substitute.

P3 commerce is available through the shared REST service at `/api/restaurants`,
`/api/restaurants/{id}/menu`, `/api/restaurants/search-dishes`, `/api/cart`,
`/api/orders` and the approval routes documented in `docs/API_CONTRACT.md`.
Order events are replayable over `/api/orders/{id}/events`. Production MCP
commerce tool registration, Genie ordering and the chat UI remain P4/P5 scope.
The authenticated official Python SDK Streamable HTTP transport remains
qualified with `initialize` and `tools/list`; both `/mcp` and `/mcp/` are
redirect-free.

## Production database

Use a dedicated Supabase project, verified TLS (`sslmode=verify-full` with the
trusted CA), role-specific DSNs, and the private `twiggy` schema. Disable the
Supabase Data API for this application. Review `db/roles.sql` manually and
follow the operational runbook in `docs/DATABASE_SCHEMA.md` before deployment.
No Supabase Auth integration is used.

Expired evaluation accounts are cleaned with the explicit command
`uv run python -m scripts.cleanup_eval_accounts --confirm`. Configure
`RETENTION_DATABASE_URL` with the dedicated retention role first. Use
`--dry-run` to inspect eligibility; the command never deletes member accounts,
uses bounded `SKIP LOCKED` batches, and logs only aggregate counts.

## Native Genie (P5)

Run the API and web app from the same checkout. In development/CI the default
`GENIE_PROVIDER=deterministic` provider is reproducible and never used in
production. Production requires `GENIE_PROVIDER=openai_compatible`, a server-only
`GENIE_API_KEY`, `GENIE_MODEL`, `GENIE_API_BASE_URL` and `GENIE_MCP_URL` pointing
at the backend `/mcp` origin. The graph uses the official MCP client for all
commerce operations. Browser approval routes are CSRF protected and a Genie
preview cannot be placed until the authenticated browser records the matching
normal (and, above INR 2,000, high-value) approval.

Chat endpoints are `POST /api/genie/threads`, `GET /api/genie/threads/{thread_id}`,
`POST /api/genie/threads/{thread_id}/turn` (authenticated SSE), replay at
`/events`, and browser approval challenge, commit and decline routes.

### P5.1 provider and browser verification

The selected production provider is Groq GPT-OSS-120B through the OpenAI-
compatible endpoint:

```dotenv
GENIE_PROVIDER=openai_compatible
GENIE_API_BASE_URL=https://api.groq.com/openai/v1
GENIE_MODEL=openai/gpt-oss-120b
GENIE_API_KEY=<server-only-secret>
```

Provider output is independently validated as a typed intent. Deterministic
provider mode is for development/CI only. Run `pytest -q`, the guarded
PostgreSQL suite, and the hosted browser job before claiming commerce
acceptance. See `reports/P5.1_IMPLEMENTATION_REPORT.md` for the exact measured
limitations and sanitized Groq evidence.
