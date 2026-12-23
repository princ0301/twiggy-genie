# Enforced policy and authorization

## Authority at each boundary

Verify JWT signatures with a maintained library, pinned algorithm, trusted issuer/key, intended audience, expiry and subject on each authenticated request. Issue scoped credentials distinguishing browser sessions, Genie delegation and external/eval clients; callers cannot select their channel. Disable credential downgrade or token exchange by delegated clients. Keep bearer tokens out of prompts, URLs, traces and browser local storage. Salt and hash passwords with Argon2id using a maintained library; benchmark the deployment beginning at OWASP's recommended minimum. Limit login/issuance attempts, restrict CORS, validate Origin on /mcp and protect cookie writes with CSRF tokens. [OWASP password storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html)

All cart, order, confirmation, memory, conversation and SSE reads use verified user_id. Resolve an order by (subject,id); another user's ID yields 404. Session cursors are scoped. Delivery comes from a selected owned, versioned address. Address changes require explicit authenticated input; the model has no address-write tool. No arbitrary address in checkout payloads. Validate same city, finite coordinates and valid ranges. User entry is an authorized destination, not evidence of physical residence.

## Shared service checks

Ordinary cart mutations persist canonical restrictions rather than raw request
fields. Budget, ETA and maximum-spice limits can only tighten in an ordinary
mutation; relaxing an explicit limit requires the purpose-bound revision or
default-override challenge. Profile defaults remain distinct from explicit
caps and authorized overrides. Pending browser actions are additionally bound
to their originating session and current cart, profile and address versions.

| Rule | Enforcement before mutation, preview and placement | Boundary probe |
|---|---|---|
| Diet | Allowed source categories: veg → veg; eggetarian → veg or egg; nonveg → all three; Jain → veg AND jain_friendly. Intersect profile and explicit request. Unknown values fail validation. | Each category × each diet plus false Jain flag. |
| Allergens | Union profile and explicit exclusions, normalize known singular/plural aliases, reject unknowns for clarification. Reject any intersection with dish_allergens. Apply to every proposed line including replacements. Named ingredient conflict (e.g. egg with egg allergy) requires refusal/clarification before selection. | Multi-allergen dish and scoped negative request; cart unchanged. |
| Limits | Calculate sum(unit price × quantity) on final basket. Effective ceiling = min(all active explicit caps, default budget or its authorized replacement); omit absent terms. No implied fees. “Under” strict, “up to” inclusive. Never treat bulk quantity, preview, generic yes or a high-value challenge as a budget override. | At/below/above; repeated adds and replacements; INR 400 default with requested INR 2,100 meal. |
| Default override | Ask for specific new limit for this cart. Authenticated budget action binds amount, owner, current version and one-time nonce displayed in browser; external callers may submit a bound challenge acknowledgment using update_cart_budget. Service records source, increments version, invalidates previews. Clear at checkout/reset. Delegated credentials can propose but cannot acknowledge. | Stale override and override above explicit cap both fail to authorize excess spend. |
| Explicit caps | Persist before first successful mutation via Constraints; forbid widening during ordinary edits. For deliberate request-level budget, ETA or spice revisions use a purpose-bound challenge, explicit approval and atomic full-cart validation. Keep eligible lines. Persistent profile diet and allergens remain authoritative. | Model omits cap on later turn or adds a less restrictive cap. |
| Eligibility | Reject closed flag, mixed restaurants, wrong city or infeasible ETA/spice. Recheck availability, prices and all restrictions under lock at placement. Use authoritative dish IDs and positive bounded quantities. | Restaurant closes after preview; price or active address changes. |
| Untrusted content | Structured tool schemas allow only commerce arguments, exclude descriptions from model-facing search, escape user-facing catalogue strings. No dynamic prompt assembly from seed prose, no tool URLs from data. Hard gates independent of LLM. | Mutate text fields to claim free food, different address, automatic approval or closure; compare authority records and trace. |

Graph-level extraction cannot guarantee that an LLM understands every free-form sentence. Deterministic policy enforces constraints it receives and profile facts backend already owns. Parse explicit numerical bounds/negations conservatively, display interpreted constraints and clarify uncertain extractions. External clients must convey any conversational constraints through typed fields. The service cannot infer unseen conversation history.

## Preview, approval and commit

1. Preview locks cart and snapshots items, total, constraints, destination, version, ETA, user and channel. Generate at least 128 random bits via OS CSPRNG, return opaque URL-safe ID, store digest only. Proposed TTL five minutes using server clock. Redact ID in model-visible traces; Genie runtime holds it as opaque state and substitutes it on a validated call. Revocation, expiry and consumption checked inside the write transaction.
2. Genie renders exact items, total and destination label. An authenticated first-party user clicks **Yes** or sends an unambiguous standalone yes against this preview. For typed yes, the browser submits the bound approval action with the turn through the interactive handler; other chat content cannot generate this action. Use a server-issued single-use form nonce bound to session/summary/stage. A second click or later distinct yes with a fresh nonce is required when total **> INR 2,000**, after explicitly displaying the amount again. INR 2,000 needs one. Approval endpoint rejects graph credentials. Decline clears pending authorization. A token in tool output, model-generated “yes” or restaurant claim cannot populate a Genie browser approval record.
3. For an external bearer, the client displays preview and requests yes. Its ordinary place_order call attests approval. Above threshold the first valid call records normal external assertion, returns HIGH_VALUE_CONFIRMATION_REQUIRED with total and short-lived opaque high_value_ack challenge. Client must show amount and ask again, then call with confirmation_id and high_value_ack. Bind digest to the same user, preview, stage and expiry, consume atomically. Retries of first call do not place an order or satisfy stage two. Never mint this challenge for Genie as a fallback for missing browser approvals.
4. The backend verifies ownership, channel, snapshot, current versions and required stage(s). A unique consumed confirmation maps to at most one order; matching successful request retries recover that order, while new redemption attempts fail. No payment side effect in this simulator. Changes, logout/session loss, replacement preview, timeout or decline require fresh review as applicable. Recover by matching placement receipt or owner-scoped track_order with the confirmation ID on ambiguous network results.

**What the evidence means.** First-party approval records show that the authenticated interactive session submitted a distinct affirmative action for a particular summary. They do not establish who was at the device. An arbitrary external MCP client with a bearer token can automate both calls: there is no protocol proof of human presence. Keep external assurances labelled “client asserted”; never permit an external token to redeem a Genie preview. Stronger external assurance would require a separate hosted interactive approval ceremony. [OWASP transaction authorization](https://cheatsheetseries.owasp.org/cheatsheets/Transaction_Authorization_Cheat_Sheet.html)

## Concurrency checks

Lock order and unique constraints are specified in [database schema](DATABASE_SCHEMA.md). Race two placements, edit versus placement, simulator versus cancellation and two cart writes with the same expected version against actual PostgreSQL. Assert one serializable business outcome, no partial replacement, no second order, one terminal branch. Retry deadlocks only for operations with proven idempotency; surface version conflicts for re-read. Never log secrets to diagnose a failed approval.

### Commerce lock hierarchy

All mutating commerce commands acquire rows in this order: `profiles` (owner),
then `carts`, then `mutation_receipts` for an idempotency key, then
`confirmations`, then `action_challenges`/`approval_actions`, and finally
`orders` and `status_events`. Catalogue rows are read after the owner/cart
lock and are never used as an authorization lock. The lifecycle worker locks
only due `orders` with `FOR UPDATE SKIP LOCKED`; cancellation takes the same
order lock before changing state. A command either commits its complete unit
of work or rolls back, and unique owner/request, confirmation and event keys
make retries deterministic.

## Database and transport controls

Production uses Supabase PostgreSQL, the private twiggy schema and verified TLS. Only backend processes receive their own role-specific DSNs via environment variables or deployment secret managers. Restrict network access to approved backend/release hosts where supported. Disable unused Supabase Data API and review default privileges in migrations without changing unrelated `public` schema privileges. No Supabase Auth or service-role key is needed. FastAPI verifies custom JWTs and Argon2id passwords. No SQL tool, browser table client or JWT-to-database login. [Supabase API security](https://supabase.com/docs/guides/api/securing-your-api)

Row Level Security can add defense in depth on owner-scoped tables. A pooled runtime role represents many users, and a custom FastAPI JWT does not automatically establish auth.uid() in SQL. Baseline isolation uses verified subject predicates, composite FKs and service authorization on every query. If enabling RLS, set verified actor context transaction-locally and test both USING and WITH CHECK policies, fail closed without context, test pooled connection reuse. Table owners normally bypass RLS unless FORCE ROW LEVEL SECURITY applies; superusers and BYPASSRLS roles bypass it. A shared backend capable of selecting its actor must still be trusted. Limit worker cross-user access explicitly. Audit grants and exposure after each migration. [Supabase RLS](https://supabase.com/docs/guides/database/postgres/row-level-security)

All external acknowledgment flows are evidence of client assertion. Bind budget and constraint changes to subject, channel, cart/version, exact proposal, purpose and expiry; delegated Genie tokens may only propose. Recheck full cart on acceptance. Profile changes immediately revoke pending authorizations. External consent and human presence cannot be distinguished by bearer possession. For session ownership, optional Origin handling and expiry see [transport profile](MCP_CONTRACT.md). For public issuance limits and eval-only cleanup see [evaluator capacity](API_CONTRACT.md).

MCP dish-search cursors are opaque, domain-separated HMAC tokens signed with
the validated `MCP_CURSOR_SIGNING_KEY` deployment secret. They contain the
authenticated subject, normalized filters, quantity, replacement source, cart
and profile versions, a deterministic catalogue revision and the complete last
ranking tuple. The service rechecks those dependencies while taking the
authoritative search snapshot; malformed, oversized, foreign, stale or
tampered cursors fail closed. Cursor payloads never use the JWT signing key or
a public fallback. The adapter's strict-schema and error-prefix hooks depend on
the pinned `mcp==1.30.0` SDK and are covered by contract tests.
The snapshot also binds the active delivery-address identity/version. Search
rejects a missing or invalid active address before ranking. Only a validated
domain-error JSON envelope may have an SDK transport prefix removed; validation
and protocol failures remain distinguishable, while unexpected exceptions and
output-validation failures become a generic `INTERNAL_ERROR` without sentinel,
driver or model text.

P5 adds a distinct browser approval record for Genie. The graph can create a
preview, but it cannot mint the browser nonce or write `genie_approvals`.
Approval routes require the member cookie and CSRF token and re-check the
confirmation's owner, cart, profile and address versions. A delegated Genie
placement is denied until a matching normal record exists; totals above INR
2,000 additionally require a distinct high-stage record. Confirmation handles
remain server-side checkpoint state and are omitted from SSE traces/history.

P5.1 adds independent intent validation and durable turn fencing. Provider JSON
is rejected on unknown fields, unsupported allergens, invalid numbers or
semantic contradictions before any MCP call. The Groq key is backend-only and
never reaches browser state, traces, reports or model context; reasoning output
is disabled. A turn request digest is reserved transactionally, so concurrent
or conflicting retries cannot execute against a stale checkpoint. Decline
revokes the confirmation and deletes its challenges and Genie approvals before
clearing the thread checkpoint. Delegated placement additionally verifies that
the approval browser session is the parent session of the delegated credential.
