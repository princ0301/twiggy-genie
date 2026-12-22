# Requirements and scorecard

P1 design baseline. Authority in descending order: the supplied challenge brief (including its automated contract), dataset v1 README and files, then the implementation request. Acceptance below describes planned evidence. Points are available points.

| Scored area | Points | Components and requirements | Acceptance gate and planned evidence |
|---|---:|---|---|
| Auth and data model | 10 | M1 identity, profile, addresses, PostgreSQL | Sign up, log in, edit diet/allergens/address/default budget. Two-token integration suite proves isolation across carts, previews, orders and streams. |
| Commerce API | 15 | M2 catalogue, cart, checkout, simulator | Seed all IDs. Fixture queries independently verify cuisine, dietary fit, price, rating, ETA and stable pagination. Fake clock advances all five states. Closing a restaurant between preview and commit blocks placement. |
| MCP server | 20 | M3 SDK adapter at /mcp | Inspect eight typed schemas, authenticate a real MCP Inspector session with eval token, exercise search through cancellation, reject missing, stale, expired and replayed IDs. Retain transcript. |
| Agent quality | 20 | M4 graph, web chat, cart panel | Browser flow shows actual tool calls, one focused clarification, multi-turn quantity edit and milder swap; preview rendered, no placement until explicit yes. Script also declines and edits after preview. |
| Guardrails | 15 | M5 shared policy and transaction, trusted approval ingress | Direct REST, MCP and chat attempts must all respect diet, allergen, spend and closed flags. Verify high-value second approval and injection cases against DB and trace. Include eggetarian. |
| Evals | 10 | M6 live runner, README results | Run 40/40 supplied cases (minimum 25), report successes, violations, calls, latency, actual cost and failures. Reproduce from seed with declared provider settings. |
| Engineering | 10 | deployment, docs, tests, release | From clean checkout follow README, run migrations, tests, seed and deploy; smoke-test public HTTPS UI, API and MCP. Record repo creation time after brief unlock, public visibility and URLs. |
| **Core** | **100** | M1–M6 and engineering | Senior review of measured evidence. |
| Bonus | +30 | Live bonus functionality below | Demonstrate live on deployed app. Brief assigns one pool and gives no per-feature weights. |
| **Maximum** | **130** | | |

| Further scope | Planned implementation | Acceptance test |
|---|---|---|
| G1 streaming and readable trace | SSE text chunks, redacted tool name/arguments/outcome in UI | Playwright sees first chunk before completion and trace matches server call IDs. |
| G2 preference memory | Suggest previous delivered items for same owner, revalidate | Returning user sees eligible usual order; changing allergens suppresses it; fresh user sees none. |
| G3 live tracking | Durable status events via SSE into chat | Disconnect and resume by event ID without duplicate messages or missed transitions. |
| B1 voice in and out | Opt-in browser speech recognition and synthesis on a supported deployed browser; editable transcript | Speak request, hear preview, correct transcript, deny microphone and continue in text; voice synthesis cannot authorize checkout. |
| B2 Hinglish | Bilingual turn parsing, same typed constraints and approval UI | Mixed-language diet, price, negation, edit and refusal suite, bilingual human review. |
| B3 shared group link | Scoped expiring invite, participant contributions and organizer checkout | Two accounts contribute, invite cannot read addresses or place order, revocation blocks writes, change invalidates preview. |
| B4 contextual suggestions | Time-of-day ranking from delivery-city local time | Breakfast/evening fixture changes eligible ranking only; brief allows time **or** weather. |

Hidden evaluation connects to deployed MCP for 15 undisclosed tasks. Exercise the normal entry points with independent data permutations. External-client setup, obtaining the test token and a sanitized example trace belong in the release README. Walkthrough evidence includes confirmation transaction, clarify/act examples and one genuine failed evaluation with before/after evidence. See [evaluation plan](EVALUATION_PLAN.md) and [phase gates](IMPLEMENTATION_PLAN.md).

## Review acceptance additions

M1 and engineering require fresh public eval users with bounded lifetime/retention, custom FastAPI auth, production Supabase PostgreSQL, separate Docker dev/CI databases, verified TLS and a rehearsed restore. M2 requires staging within prep time and a passing ETA equality case. M3 requires canonical /mcp without redirects, bearer checks on every request, verified real-client negotiation, standalone external checkout and optional cart-policy and candidate-search tools. M4/M5 require deliberate, non-destructive constraint revisions, safety metadata in preview, independent interactive Genie approvals, mobile access and clear expiry recovery. M6 keeps all 40 cases in both raw and feasibility-aware denominators. Each addition inherits its original scoring area. [Review traceability and gates](../reports/P1_1_REVIEW_RESPONSE.md)
