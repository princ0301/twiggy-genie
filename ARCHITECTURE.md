# Twiggy Genie architecture

The commerce service owns every price, eligibility decision and state transition. Two adapters translate REST and MCP messages into the same typed commands with a verified principal. Genie uses a network MCP client, including for reads and previews. A general assistant can use the same endpoint directly.

```mermaid
flowchart LR
  Browser[Next.js chat, trace and live cart] -->|HTTPS / SSE| Edge[Same-origin gateway]
  Edge --> Web[FastAPI identity, chat and REST]
  Web --> Graph[LangGraph conversation]
  Graph -->|redacted context| Model[Configured tool-calling LLM]
  Graph -->|SDK client, delegated user JWT| MCP
  External[External MCP client] -->|HTTPS /mcp + bearer| MCP[Official SDK adapter]
  MCP --> Service[Commerce commands and queries]
  Web --> Service
  Worker[Simulator] --> Service
  Service --> PG[(Supabase PostgreSQL / private twiggy schema)]
  Web -->|owner-scoped event replay| Service
```

```mermaid
sequenceDiagram
  actor U as User
  participant UI as Genie UI
  participant G as Graph
  participant M as MCP
  participant C as Commerce
  U->>UI: Add dish, then preview
  UI->>G: Authenticated turn
  G->>M: add_to_cart then preview_order
  M->>C: Validate, persist cart, issue preview
  C-->>UI: Summary via MCP result and chat stream
  U->>UI: Yes on this preview
  UI->>C: Record bound user action via authenticated REST
  Note over UI,C: Above INR 2000 collect a second distinct approval
  UI->>G: Resume approved turn
  G->>M: place_order with confirmation_id
  M->>C: Lock, revalidate, consume and commit
  C-->>UI: Order via MCP result; subsequent events via SSE
```

## Planned repository boundaries

| Path | Responsibility and dependency direction |
|---|---|
| apps/web | Next.js, TypeScript, Tailwind and selected shadcn/ui controls for auth/profile, keyboard-accessible chat, cart, approval and tracking. Browser calls same-origin web API. |
| backend/commerce.py | Domain policy, catalogue eligibility, money, ETA, cart, confirmation, approval and order commands. Takes actor, typed inputs, clock and unit of work. Independent of HTTP and LLM. |
| backend/storage | SQLAlchemy 2.0 repositories using psycopg 3, PostgreSQL transactions, Alembic migrations, validated idempotent seed by source ID. |
| backend/api and backend/mcp | FastAPI/Pydantic REST and official Python MCP SDK Streamable HTTP. Share schema types and error vocabulary. Adapters handle auth and serialization. |
| backend/agent | LangGraph state, provider interface for messages, tool schemas, streaming and usage. Only MCP transports commerce commands. Browser approval handler runs outside graph. |
| backend/worker.py | Separately runnable simulator; polls due orders, locks with `FOR UPDATE SKIP LOCKED` and appends one lifecycle transition per transaction. |
| evals, tests | Live runner, independent oracle, pytest service/contract/concurrency suites and Playwright flows. Fixtures never imported by production. |
| docs, reports | Contracts, decisions and phase evidence. |

## Deployment and trust

Docker services for Next.js, one ASGI service (REST, chat and mounted /mcp), and a simulator process from the same Python image. Production uses managed Supabase PostgreSQL. Development and CI each use isolated Docker PostgreSQL with the same major version and migrations. Route by path under one TLS origin; disable proxy buffering for SSE, send keepalives and handle reconnect. One deployment can scale HTTP replicas independently of workers. Persist conversation checkpoints and events before emitting completion. Bound model timeouts, turns, result pages and SSE connections. A failed provider call leaves cart state inspectable. Health probes separate liveness from DB/migration readiness.

Use uv and pnpm lockfiles, pinned SDK protocol integration tests and GitHub Actions for migration, lint/typecheck, unit, PostgreSQL integration, browser and real-transport smoke suites. Apply migrations once per release before serving traffic. Seed in a transaction and verify counts/checksum; abort on an unexpected dataset version. Application hosting and LLM provider remain configurable. Inject deployment secrets at runtime. Redact tokens, addresses and model inputs in operational logs, correlate using request, turn, tool-call and order IDs.

The browser and external clients are untrusted. Auth middleware supplies identity. Chat data, tool text and model output cannot grant permissions. Only the shared commerce service writes commerce state; REST and the eleven P4 MCP tools are adapters that call the same functions. Only necessary catalogue fields and pseudonymous context reach the model. Postgres is the coordination point for ownership, approvals, worker races and stream recovery. See [security](docs/SECURITY.md), [REST](docs/API_CONTRACT.md) and [MCP](docs/MCP_CONTRACT.md).

### P4 MCP boundary

`backend/mcp_server.py` mounts the official Python SDK as stateless Streamable
HTTP at `/mcp`. `backend/mcp_tools.py` owns only typed serialization,
pagination cursors and error translation; it has no table access. Every request
is authenticated by the transport wrapper before SDK dispatch, and every tool
obtains the principal from the authenticated ASGI scope before opening a
short-lived SQLAlchemy session. Restaurant descriptions are not projected to
the model-facing output. The eight mandatory commerce tools and three optional
extensions are contract-frozen in `tests/test_p4_mcp_contract.py`.
Dish-search pagination is keyset-based rather than encoded offsets and is
invalidated by cart, profile, address or catalogue changes. Catalogue revisions
canonically include every restaurant/dish eligibility, ranking and ETA field,
including dish allergens. PostgreSQL searches use a repeatable-read snapshot so
the revision and ranked candidates cannot straddle a concurrent update.

P3.1 hardening keeps preview summaries canonical through placement, stores
immutable preparation/travel snapshots on orders, and encrypts recoverable
confirmation handles with the deployment key. Pending-action discovery is
read-only; nonce issuance is an explicit CSRF-protected command. Commerce
mutations follow the documented profile/cart/receipt/confirmation/order lock
hierarchy, while the lifecycle worker catches up absolute deadlines using
`FOR UPDATE SKIP LOCKED`.

P3.2 additionally canonicalizes persisted cart restrictions so ordinary edits
cannot widen explicit limits, binds pending actions to their originating
session and current versions, verifies decline nonce confirmation digests, and
rejects replacement quantity overflow without truncation.

P4.2 requires operation-aware quantity validation shared by REST and MCP: set
must specify a final quantity, while add/remove/replace retain their documented
omission semantics. Search candidates are projected with merged quantities,
restaurant compatibility, complete-basket constraints and address readiness;
replacement may remove an otherwise newly-ineligible source only when the
resulting basket remains policy-compliant. MCP proposal challenges return the
locked authoritative cart version. SDK error-prefix normalization preserves
approved domain envelopes, distinguishes schema failures and sanitizes all
unexpected output/adapter failures.

### Production database boundary

FastAPI owns identity, Argon2id password verification and JWT issuance. Supabase supplies PostgreSQL only. The browser and LLM have neither database credentials nor a table API. API requests, MCP calls, simulator transitions and tracking reads all enter the shared commerce service. Use separate SQLAlchemy engines for web, worker and release jobs. Place application objects in the non-exposed twiggy schema and disable the unused Data API. The environment-specific connection budget, migration path and recovery procedure are part of the [database runbook](docs/DATABASE_SCHEMA.md).

### P5 native Genie boundary

`backend/genie_agent.py` is a bounded LangGraph state machine. It uses the
official Python Streamable HTTP MCP client for every catalogue, cart, preview,
placement, tracking and cancellation operation; graph nodes never import the
commerce mutation functions. `Conversation` and `Turn` persist owner-scoped
checkpoint/history state. A delegated MCP child credential is minted only for
the current authenticated member request and is never returned to the browser
or provider. `GenieApproval` records a separate, CSRF-protected browser action
for a version-bound Genie confirmation before delegated placement is allowed.

### P5.1 hardening boundary

P5.1 keeps the graph on the official Streamable HTTP MCP path and removes the
local LangGraph fallback. Provider output is validated by `AgentIntent` before
any tool call; Groq GPT-OSS-120B uses strict structured output when available,
with one bounded JSON repair and application-side validation. Browser approval
and decline remain trusted REST actions; the model cannot mint, redeem or
revoke approval capabilities. Genie turns reserve a durable request row before
model/MCP work and stream sanitized events through a bounded SSE queue. Cart,
preview, approval and placement policy remains in `backend/commerce.py`.
