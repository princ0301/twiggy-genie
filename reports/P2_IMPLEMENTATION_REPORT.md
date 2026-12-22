# P2 implementation report

## Executive summary

P2 implements the foundation authorized after the P1/P1.1 pass. The repository
now has a typed FastAPI backend, SQLAlchemy 2.0 models, an Alembic migration,
transactional v1 catalogue validation and seeding, custom Argon2id and JWT
authentication, profile/address endpoints, the exact public evaluation token
endpoint, health endpoints, an authenticated official MCP Streamable HTTP
transport foundation, a frontend scaffold, Docker/CI configuration and a
PostgreSQL-only test suite.

Full commerce search and ordering, the eight commerce MCP tools, LangGraph,
the complete Genie interface, live LLM evaluation and bonus features remain
out of scope for P2.

## Repository structure

| Path | Purpose |
|---|---|
| `backend/api.py` | FastAPI routes, error handling, CORS, request IDs, health and MCP mount |
| `backend/auth.py` | Argon2id passwords, JWT validation, sessions, revocation and CSRF |
| `backend/config.py` | Pydantic settings with production TLS/security validation |
| `backend/db.py` | SQLAlchemy engine and session factory |
| `backend/models.py` | Private `twiggy` schema models and constraints |
| `backend/service.py` | Shared user, profile, address and evaluation use cases |
| `backend/seed.py` | Read-only source validation and transactional idempotent catalogue seed |
| `backend/mcp_server.py` | Official Python SDK Streamable HTTP foundation and bearer/origin gate |
| `alembic/` | Migration environment and foundation revision |
| `db/roles.sql` | Reviewed role-provisioning template with placeholder credentials |
| `apps/web/` | Minimal Next.js/TypeScript/Tailwind scaffold |
| `tests/` | Unit, smoke and PostgreSQL-only integration tests |
| `.github/workflows/ci.yml` | Backend and frontend CI jobs |

## Implemented requirements

- Typed environment configuration covers development, test, staging and production, database URLs, TLS, pool bounds, JWT issuer/audiences/lifetimes, cookies/CSRF, origins, evaluation quotas and MCP settings. Production rejects the development JWT key, non-verified TLS and insecure cookies.
- SQLAlchemy 2.0 uses `psycopg` 3 and puts application tables in the private `twiggy` schema. Models include users, profiles, allergens, addresses, restaurants, dishes, carts, cart items, sessions, confirmations, orders, order items, status events, memory, conversations, turns, receipts and action challenges.
- Catalogue IDs, composite owner keys, single-restaurant cart keys, integer prices, immutable order metadata, version columns, checks, indexes and foreign keys are represented in the model metadata and migration.
- Custom authentication uses Argon2id and HS256 JWTs with required issuer, audience, subject, session, JTI, issue/expiry and scope claims. Session rows contain only a digest of the JTI. Logout revokes the session. Cookie writes require a matching CSRF header.
- Member signup and login, profile reads/patches, owned address creation/listing/selection and optimistic profile version checks are implemented. Profile changes retain cart lines, advance versions and clear default overrides.
- `POST /api/eval/token` accepts the exact profile object, validates before allocation, creates a fresh eval user/profile/cart and deterministic city fixture address in one transaction, returns exactly `{"token":"..."}`, sets `Cache-Control: no-store`, and issues a two-hour MCP-scoped token after the transaction has committed.
- The MCP foundation authenticates every request, validates bearer scope/audience/session, checks configured Origin values, supports canonical `/mcp` and `/mcp/` without redirects, and delegates transport handling to the official Python SDK. P2 registers no commerce or diagnostic tools.
- Liveness and database readiness endpoints, correlation IDs, structured error envelopes, safe exception handling and engine cleanup are present.
- `uv.lock` and `apps/web/pnpm-lock.yaml` pin the resolved Python and frontend dependencies. The frontend is scaffolding only.

## Dependency versions

The lockfiles resolve Python 3.12-compatible versions including FastAPI 0.168.4,
Pydantic 2.14.4, SQLAlchemy 2.0.59, psycopg 3.3.10, Alembic 1.20.1,
argon2-cffi 25.1.0, PyJWT 2.15.1, official `mcp` 1.30.0, pytest 8.4.2,
Ruff 0.17.8 and mypy 1.20.2. The frontend uses Next.js 16.5.3, React 19,
TypeScript 5.7.2, Tailwind 3.4.17 and ESLint 9.17.0.

## Database and seed evidence

The PostgreSQL dialect compiles all 20 model tables and Alembic renders the
foundation schema plus version table. The source audit and seed validator verify
the expected archive SHA-256, 120 restaurants, 3,000 dishes, 40 intents,
restaurant foreign keys, 25 dishes per restaurant, field-level CSV/JSON parity,
allergen vocabulary, numeric ranges, original IDs, spice level zero and raw
descriptions. Evaluation expectations are never read by the production seed.

Against disposable Docker PostgreSQL, migration created all 21 schema tables,
the seed command succeeded twice with 120 restaurants and 3,000 dishes, and the
PostgreSQL integration test completed. The Alembic transaction boundary and seed
parent/child flush ordering were corrected during this verification. No
production Supabase deployment or schema change is claimed; remote verification
remains a separate deployment step.

## Authentication and API examples

Signup:

```http
POST /api/auth/signup
Content-Type: application/json

{"email":"user@example.test","password":"correct horse battery staple","profile":{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}}
```

Successful response is `201` with `{"token":"<jwt>"}` and secure-session/CSRF
cookies. Login has the same token response shape. The public evaluator request
is:

```http
POST /api/eval/token
Content-Type: application/json

{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}
```

Its successful body has exactly `{"token":"<fresh-mcp-bearer>"}`. Invalid
profiles are rejected before the user provisioning service is called.

## MCP transport verification

The official SDK resolved to `mcp==1.30.0`. Local ASGI smoke checks verified
`GET /health/live` returns 200 and both `/mcp` and `/mcp/` return 401 without a
bearer, with no redirect. With disposable PostgreSQL available, the real SDK
HTTP client completed authenticated `initialize` and `tools/list` (zero tools by
design in P2). Deployed and Inspector verification remain pending P3
infrastructure availability.

## Tests and actual results

Executed in the local environment:

```text
uv run ruff check backend tests scripts       PASS
uv run mypy backend                            PASS
uv run pytest -q                               10 passed
uv run alembic upgrade head --sql             PASS (offline SQL rendered)
uv run python scripts/audit_dataset.py        PASS
pnpm --dir apps/web lint                       PASS
pnpm --dir apps/web typecheck                  PASS
pnpm --dir apps/web build                      PASS
```

The 10 tests include the PostgreSQL schema test and official SDK
initialize/tools-list exchange against an isolated `twiggy_test` database. No
coverage percentage is reported because coverage tooling was not part of the
P2 dependency set.

## Supabase status

Supabase PostgreSQL remains the approved production provider. The runtime,
worker, migration and seed URL settings, verified TLS requirements, private
schema, role template and Data API boundary are documented. No credentials are
present and no paid infrastructure was provisioned. Production plan limits,
connection availability, pooler compatibility, backup retention and restore
drill remain deployment gates.

## Known limitations and risks

- Production Supabase connectivity, plan limits and restore drills have not been
  verified; local disposable PostgreSQL behavior is verified.
- The process-local limiter must be replaced or fronted by a shared quota store before horizontally scaled deployment.
- The current MCP transport has no tools by design. P3 must add principal-aware commerce adapters without bypassing the shared service.
- Browser sessions are represented by the API cookie and CSRF pair. The full Next.js interactive approval UX is not implemented.
- Error, logging and settings behavior needs production proxy and secret-manager qualification.

## Deviations

No approved commerce contract was changed. The P2 implementation deliberately
does not implement the full commerce API, commerce MCP tools, ordering agent,
Genie chat, voice, group orders or live evaluation. The only externally blocked
evidence is PostgreSQL-backed execution and deployed MCP qualification.

## Recommended next steps

Review the updated local PostgreSQL evidence and approve the P2 foundation
before P3 commerce implementation begins. Production Supabase plan limits,
connection pooling and restore drills remain deployment gates.
