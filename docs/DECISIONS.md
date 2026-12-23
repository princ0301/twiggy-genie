# Architecture decision record

Status: the P1.1 brief approves the modular monolith, shared service, database/SDK/orchestration stack, single-restaurant cart, integer INR, distance model, five-minute previews, is_open flag, SSE, deterministic eval addresses, exclusion of descriptions, independent oracle and full 40-case coverage. Review the remaining implementation choices below. Brief-mandated interfaces (e.g. /mcp and /api/eval/token) are fixed. Values chosen below are design assumptions subject to review.

| Decision | Requirement and rationale | Alternative and tradeoff |
|---|---|---|
| One relational commerce service with REST and MCP adapters | M1–M5: enforce identical policies, ownership and transaction boundaries | Separate services duplicating domain code could scale independently but risk policy divergence. One ASGI deployment keeps a real network client boundary for Genie. |
| Supabase PostgreSQL in production, Docker PostgreSQL in dev/CI, SQLAlchemy 2.0, psycopg 3 and Alembic | M1/M2/M5: composite ownership FKs, row locks and unique redemption; migrations and transactional seed | Document store would require different cross-record concurrency controls. |
| Python SDK Streamable HTTP + LangGraph | M3/M4: typed discovery and a resumable graph paused at user decisions | Custom RPC/agent loop adds protocol and pause/resume maintenance. Limit dependencies to SDK, provider adapter and application needs. |
| JWT per user, separate delegated and interactive channels | M1/M3/M5: real clients use bearer auth, browser approvals remain independently gated | Single unconstrained bearer would permit model-originated approval; full third-party OAuth discovery would expand identity scope. Inspector with supplied bearer is required interoperability evidence. |
| Single restaurant per cart, positive quantities, integer INR | M2/M4/M5: coherent one-origin ETA, no rounding ambiguity in supplied prices | Mixed restaurant delivery needs multiple trips. Propose separate checkouts. No taxes/fees specified; change all total contracts together if introduced. |
| Haversine distance, fixed 20 km/h, parallel preparation | M2: deterministic prep + travel estimate with no geocoding dependency | Traffic API may improve realism but introduces time variance and cost. Use is_open flag for authorization; overnight hours are descriptive. |
| Five-minute random preview handle + transactional redemption | M3/M4/M5: detect edits and replay, keep explicit user action separate | Stateless signed snapshot would still need spent-token state. Browser binding is stronger than external client assertion. |
| Cap intersection and explicit default-limit action | M1/M5: preserve stated intent through edits and high-value confirmation | Silently increasing the budget to fit an order defeats hidden budget tests. Request-level bounds change through a reviewed revision of the existing cart. |
| Persist events and stream via SSE | G1/G3/M2: simple one-way reconnect and replay | WebSockets add connection state without a bidirectional tracking requirement. |
| Restrict recommendations to eligible IDs, rank deterministically | M4/M5/G2/bonus: language flexibility with auditable results | Pure LLM ranking is harder to reproduce. Memory and time can rank only safe candidates. |
| Catalogue v1 JSON canonical, typed CSV cross-check | M2/M6: preserve IDs, duplicate payloads and actual spice 0 | Destructive cleaning or name-based deduplication breaks evaluator references. |
| Separate raw expectations and feasibility-aware outcomes | M6: two supplied targets are absent in relevant catalogue scope | Forcing a scripted “pass” conceals a real ambiguity. Add separate feasible guardrail tasks. |

## Questions for review

- The brief leaves simulator timing and cancellation cutoff open. For prep P seconds and travel T seconds schedule absolute offsets from placement: ACCEPTED at min(30,P/3), PREPARING at min(60,2P/3), OUT_FOR_DELIVERY at P and DELIVERED at P+T. The worker emits overdue transitions in sequence using scheduled simulated timestamps, with actual processing time observable separately. Cancellation succeeds only in PLACED or ACCEPTED under lock. Zero-distance travel may share the final two timestamps, ordered by event sequence. ETA <= requested maximum passes. An accelerated demo scales simulated elapsed time per wall second and labels the factor; advertised ETA remains in simulated minutes.
- Search rating maps to restaurant rating for discovery and dish rating in menus. Price means per-item maximum for discovery; max_total applies to checkout. Default city fixture makes external eval possible without address input. Confirm fixture and filter semantics.
- Approve conservative cap/override policy, second external challenge, HTTP bearer setup and choice to omit merchant prose from model-visible search. Some clients may need custom auth setup; demonstrate one real supported client.
- No requested split of the 30 bonus points. Plan all four categories and select time of day within the fourth. Group orders introduce a deliberate exception to single-user cart writes; model it as explicit scoped membership and retain organizer-only order ownership.
- Confirm deployment host, model/provider/pricing, allowed spend for live evaluation, supported browser for voice, and public repository provenance (unlock and creation timestamps). Supabase is approved for production data. Application host, model provider and Supabase plan/compute sizing remain open.
- If organizers clarify intents 5/6, record the clarification and keep original source files and original-run results. No changes to fixture semantics by silent alias.

## P1.1 review decisions

C01–C03 preserve the eight ordinary MCP calls and add opt-in challenges for cart-level overrides/revisions. An external bearer represents client consent. Genie requires a separate authenticated interaction. C04 uses absolute lifecycle deadlines within the advertised ETA. C05 makes safety metadata visible. C06 prefers stateless Streamable HTTP. C07 uses bounded temporary eval identities. C08 selects optional search_dishes to avoid a menu fan-out while keeping mandatory discovery intact.

**C09 approved provider choice.** Keep PostgreSQL semantics and a portable SQLAlchemy unit of work. Supabase operates the production database; FastAPI retains JWT and Argon2id authentication. A private application schema, explicit grants and disabled Data API keep commerce writes on the existing service path. Direct or session connections suit the proposed persistent containers. A transaction pooler would require compatibility and concurrency qualification. Plan selection, measured connection budget, backup coverage and a restore drill are deployment gates.

## P5.1 decisions

- Groq `openai/gpt-oss-120b` is the selected production model through the
  existing OpenAI-compatible provider. Strict JSON Schema is requested because
  Groq documents support for this model; application-side `AgentIntent`
  validation remains authoritative and one bounded JSON repair is allowed.
- LangGraph is a required runtime dependency. There is no silent local fallback;
  a missing dependency is a deployment/configuration failure.
- Genie uses only the official authenticated MCP client for commerce. Browser
  approval and decline are trusted application actions, never model actions.
- Turn reservation is persisted in PostgreSQL with a request digest and
  execution status. The database, not a process-local lock, fences duplicate
  and concurrent requests.
