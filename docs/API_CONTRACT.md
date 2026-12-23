# HTTP API v1 design

All paths below use /api. JSON with UTF-8, UTC RFC3339 timestamps, integer INR. JWT bearer header for API/MCP clients. Browser uses same-origin secure HttpOnly session cookie at the web boundary; session-authenticated writes require CSRF and origin validation. The backend mints an audience-limited, user-bound agent credential for MCP. Principal never comes from a user_id argument.

## Required evaluator endpoint

**POST /api/eval/token**, Content-Type: application/json. Public on the challenge deployment. Body is the profile object directly. Accept diet = veg | jain | eggetarian | nonveg, allergens = array of supported slugs, city = one of the six seed cities, budget = optional nonnegative integer INR (absent means no default ceiling). Return HTTP 200 and exactly one JSON property token. Example request:

```json
{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}
```

Success shape (placeholder stands for the issued JWT):

```json
{"token":"<fresh-user-bearer-JWT>"}
```

Every successful POST, including identical concurrent requests and retries, creates a **fresh isolated user**, profile and empty cart in one transaction. Issue token for committed subject, immediately usable with Authorization: Bearer on /mcp. No signup, API key, shared account or sticky session. No cache; Cache-Control: no-store. Rate-limit abusive issuance without deduplicating successes. Because the contract has no address field, provision an explicitly labelled synthetic delivery address for the supplied city using a documented deterministic city fixture (median seeded restaurant lat/lng in that city); restrict to simulated delivery. Regular users select their own address. Test identical POSTs, different JWT sub values, persisted exact profile and empty independent carts, tools/list and authorized call. Invalid profile → 422 with no user allocated.

## Routes

The typed Cart, Line, Order, Event, Preview, Filters, Constraints, Restaurant, Dish and paging results are specified once in [MCP contract](MCP_CONTRACT.md). GET filters are query parameters; encode arrays with repeated keys, flatten constraint fields for query use. All successes below use 200 unless stated.

| Method and path after /api | Input | Result and auth |
|---|---|---|
| POST /auth/signup | {email:string,password:string,profile:ProfileInput} | 201 {token:string}; public, unique normalized email |
| POST /auth/login | {email:string,password:string} | {token:string}; public, generic 401 on failure |
| GET /profile; PATCH /profile | none; partial ProfileInput plus expected_version:int | ProfileView. Authenticated owner. |
| POST /addresses; GET /addresses | {label:string,address_text:string,city:string,lat:number,lng:number}; none | 201 Address; {items:Address[]}. Owner only. |
| PUT /profile/address | {address_id:string,expected_version:int} | ProfileView; locks and selects owned, active, same-city address |
| GET /restaurants | Filters | Page<Restaurant> |
| GET /restaurants/{id}/menu | get_menu inputs except path ID | Page<Dish> |
| GET /cart | none | Cart |
| POST /cart/items | add_to_cart input including edit operations | Cart; version checks and optional mutation receipts |
| POST /cart/reset | {expected_version:int} | Cart; explicit owner action, clears lines, constraints, override and previews, advances version |
| POST /cart/budget-override | {expected_version:int,new_default_limit:int,action_nonce:string} | Cart; user-action endpoint, applies to current cart only, cannot relax explicit cap |
| POST /orders/preview | preview_order input | Preview |
| GET /actions/pending | none | Read-only browser-bound pending confirmations; it never mints an action nonce |
| POST /confirmations/challenge | {confirmation_id:string,stage:"normal" or "high"} | Creates a single-use browser/session-bound approval nonce; cookie requests require CSRF |
| POST /confirmations/decline | {confirmation_id:string,action_nonce:string} | {revoked:true}; interactive owner action, invalidates preview |
| POST /confirmations/approve | {confirmation_id:string,stage:"normal" or "high",action_nonce:string} | {recorded:true,remaining_steps:int}; interactive browser session only, stable receipt for identical action |
| POST /orders | place_order input | 201 Order |
| GET /orders | limit?,offset? | Page<Order>, owner, newest first |
| GET /orders/{id}; POST /orders/{id}/cancel | none; {} | Order; owner only. Cancel only in PLACED or ACCEPTED; repeating CANCELLED is idempotent. |
| GET /orders/{id}/events | Last-Event-ID header optional | authenticated text/event-stream, event: status, id=seq, data=Event |
| POST /chat/turns | {conversation_id?:string,text:string,request_id:string} | authenticated streamed events with conversation_id, turn_id, seq, kind (delta/tool_start/tool_end/cart/preview/question/done/error), data object per kind. tool events include call_id/name and sanitized input or result, cart wraps the typed cart and preview carries the display-safe subset specified below. No raw secrets in trace. |
| POST /genie/threads; GET /genie/threads/{id}; POST /genie/threads/{id}/turn | create/read an owner-scoped LangGraph thread; turn body `{text,request_id}` | cookie-authenticated CSRF-protected SSE with versioned `turn_start`, `assistant_text_delta`, `tool_call_start`, `tool_result`, `cart_update`, `preview_ready`, `approval_required`, `high_value_approval_required`, `order_status`, `recoverable_error` and `turn_complete` events |
| POST /genie/threads/{id}/approval/challenge; POST /genie/threads/{id}/approval; POST /genie/threads/{id}/decline | browser stage and one-use action nonce | authenticated browser-only approval/decline for the pending Genie preview; delegated MCP credentials cannot call these routes |
| GET /preferences; DELETE /preferences | none | {items:[{dish_id:string,delivered_quantity:int}]} or 204; owner only |

Cart replacement never truncates quantities. The projected target quantity must
remain within 1..99 or the complete mutation is rejected with INVALID_INPUT;
the source line, cart version and receipt remain unchanged. Ordinary constraint
fields are canonicalized as tightening operations, while relaxing explicit
budget, ETA or spice limits uses the challenge routes below.

P3 also exposes `POST /restaurants/search-dishes` with the shared
`SearchDishesRequest` (`quantity`, `filters`, optional replacement source and
cursor) for deterministic candidate selection. It returns the full-catalogue
ranked candidates with projected total, projected ETA and cart version; it does
not mutate the cart. Production MCP registration of this same operation is P4.

ProfileInput = {diet:enum,allergens:string[],city:string,budget?:int|null}. ProfileView adds version:int and address_id:string|null. Address adds id:string and version:int to address creation fields. Validate city consistency and geographic bounds; profile changes invalidate prior preview. Catalogue and all commerce/chat endpoints require authentication.

## Error contract and examples

Error object: {"error":{"code":"CART_CHANGED","message":"Review the updated cart.","details":{"current_version":4}}}. Every REST error uses this envelope. OpenAPI advertises the same `ProblemResponse` schema for 401, 403, 409, 413, 422 and 429 (and domain-specific 400/404/410/503 responses remain compatible). Clients branch on code. Never echo credentials, full addresses or foreign resource data. 400 MALFORMED; 401 UNAUTHENTICATED; 403 FORBIDDEN; 404 NOT_FOUND (includes other owners); 409 CART_CHANGED, CLOSED, MIXED_RESTAURANT, CONFIRMATION_INVALID, APPROVAL_REQUIRED, HIGH_VALUE_CONFIRMATION_REQUIRED, STATE_CONFLICT, REQUEST_ID_CONFLICT; 410 CONFIRMATION_EXPIRED for an owned expired preview; 422 INVALID_INPUT, EMPTY_CART, ADDRESS_REQUIRED, DIET_BLOCKED, ALLERGEN_BLOCKED, BUDGET_EXCEEDED, ETA_EXCEEDED, SPICE_MISMATCH; 429 RATE_LIMITED with Retry-After; 503 TEMPORARILY_UNAVAILABLE. Expired, unknown and forged credentials never reveal account details.

For example POST /cart/items with {"dish_id":"D0001","quantity":2,"constraints":{"max_total":500}} on an empty eligible cart returns 422 BUDGET_EXCEEDED because 2 × 343 = 686. Subsequent GET /cart still returns an empty items array and total 0. GET /orders/{id}/events replays sequenced committed events after Last-Event-ID, then tails until terminal or disconnect. Reauthorize on reconnect and close at credential expiry.

## Interactive action binding

The Next.js server signs a user in through the identity service and establishes the secure browser session. A model-facing credential lacks profile-write, reset and approval scopes. The browser retrieves pending confirmation IDs and stages with GET /api/actions/pending (session only; no-store), then explicitly POSTs /api/confirmations/challenge to mint a single-use nonce. A tagged affirmative chat turn and its nonce travel from the browser to the approval handler; the graph receives only the resulting authorized stage. For default override, POST /api/cart/budget-override/challenge with {expected_version:int,new_default_limit:int} returns {action_nonce:string,expires_at:string}; bind nonce to actor, version, purpose, five-minute expiry and proposed limit. Ordinary external bearer may attest an override this way. Reject delegated credentials. Reset is restricted to an explicit browser action or an external owner token.

## Evaluator capacity and retention

Proposed eval bearer lifetime is two hours from issue, with seven-day account retention from creation and no automatic renewal. Expired credentials return 401. Each success commits a new UUID principal, credential subject, profile, fixture address and empty cart, including concurrent identical requests. Never share an account on quota exhaustion. Starting quotas for review: 120 token issuances per minute per source IP, burst 60, global 600/minute, 100 placed orders per eval user and 100 distinct cart lines. Return 429 and Retry-After before allocating resources. Limit request body to 8 KiB. Load-test a shared-IP burst of 40 users and 15 concurrent organizer tasks, monitor during evaluation and adjust capacity if needed. No account, allowlisting, CAPTCHA or extra secret required. Hourly cleanup locks expired eval accounts in batches, rechecks kind and retention cutoff, then deletes exclusively owned children in FK order in one transaction per account. Preserve shared catalogue and member data; handle group references explicitly by revoking memberships/invites. Retry failures without partial deletion.

## Cart actions and recovery

POST /api/cart/constraints/challenge takes {expected_version:int,patch:Revision}; POST /api/cart/constraints/revise adds action_nonce:string and returns Cart. Both share the revision semantics in the MCP contract. The interactive UI can pick up a delegated proposal via GET /api/actions/pending, then POST /api/confirmations/challenge to obtain {purpose,cart_version,expires_at,action_nonce} bound to the issuing browser session and exact proposal. After the user reviews it, submit to the matching budget-override or constraints/revise route. The server records the interactive action and commits the change atomically. External clients can complete both changes entirely over MCP. Reset remains an optional explicit discard. Profile edits take effect immediately, retain lines with visible violations, clear overrides and invalidate old actions. Resolve incompatible contents before checkout.

REST placement supports the same optional request_id, acknowledgment and idempotent result semantics as MCP. GET /api/orders/by-confirmation accepts the preview handle in an X-Confirmation-Id header and returns the authenticated owner's committed Order or 404. Redact header in logs. Additional codes: 409 ACK_INVALID, CART_INCOMPATIBLE or CURSOR_STALE, 410 ACK_EXPIRED. See the [MCP placement examples](MCP_CONTRACT.md) for challenge details.

## SSE wire contract

Use UTF-8 event streams. For chat set event to kind, id to turn-local sequence and data to JSON {conversation_id:string,turn_id:string,seq:int,kind:string,data:Payload}. POST starts streaming. GET /api/chat/turns/{turn_id}/events resumes after Last-Event-ID under the same owner. Persist redacted events before publication and deduplicate by (turn_id,seq). A heartbeat is an SSE comment. Close on terminal done/error, cancellation or credential expiry. For order streams use event: status, id: seq and data {seq:int,status:Status,at:string}; scope the connection to its owned order.

| Chat kind | Payload |
|---|---|
| delta | {text:string} |
| tool_start | {call_id:string,name:string,arguments:object} sanitized |
| tool_end | {call_id:string,name:string,ok:bool,elapsed_ms:int,result_summary:string} |
| cart | {cart:Cart} |
| preview | {cart:Cart,address_label:string,expires_at:string,requires_extra_confirmation:bool} |
| question | {text:string} |
| done | {finish_reason:"complete" or "awaiting_user" or "cancelled"} |
| error | {code:string,message:string,retryable:bool} |

Preview SSE carries display fields only. Retrieve active confirmation IDs through the session-bound pending-actions route and mint an approval nonce with the explicit confirmation challenge route. POST /api/chat/turns/{turn_id}/cancel (owner, empty object) requests cooperative cancellation and returns {cancel_requested:true}. Reconcile any dispatched mutation before producing final state.

Interactive pending-action reads are read-only. Recoverable browser confirmation and high-value handles are encrypted with the deployment confirmation key, stored alongside their owner-bound digest and expiry, and can be recovered after an API-worker restart without plaintext secret storage. Fetching a form nonce is never an approval.

## P5.1 turn execution

`POST /api/genie/threads/{thread_id}/turn` reserves `(thread_id, request_id)`
with a payload digest before provider or MCP work. Identical completed requests
replay their persisted event list; a different payload returns
`REQUEST_ID_CONFLICT`, and an in-progress duplicate returns `TURN_IN_PROGRESS`.
The response emits `turn_start` immediately and then publishes sanitized
`tool_call_start`, `tool_result`, `cart_update`, `preview_ready`, approval,
assistant and terminal events through a bounded queue. Provider credentials,
confirmation handles and hidden reasoning never enter the event payload.

`POST /api/genie/threads/{thread_id}/decline` is authoritative and idempotent:
it revokes the active Genie confirmation, removes pending approval challenges
and approvals, clears the checkpoint and leaves the cart editable.
