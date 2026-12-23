# Remote MCP contract

Mount official Python SDK Streamable HTTP at **/mcp**. Over TLS send Authorization: Bearer TOKEN on every request. Validate issuer, audience, scopes, expiry and subject. Session IDs never confer identity. Validate supplied Origins against `ALLOWED_ORIGINS`; validate the HTTP Host independently against explicit `MCP_ALLOWED_HOSTS` so a frontend origin cannot silently authorize a backend host. Preserve the SDK DNS-rebinding protection. Support protocol negotiation and the SDK's content negotiation (Accept: application/json, text/event-stream). Pin SDK and tested protocol revision in P2. Inspector manual bearer configuration is the compatibility target. Automatic OAuth discovery in arbitrary assistants requires separate provider/client integration.

## Shared wire types

Notation: braces denote JSON objects, [] arrays, ? optional key, | alternatives. Unknown keys rejected. All IDs are strings. INR prices and minute estimates are integers. Rating and coordinates are numbers. Bounds are inclusive unless specified. Page defaults limit=25 (1..100), offset=0 (nonnegative); Page<T> = {items:T[],next_offset:int|null}. Stable secondary sort by ID. Errors use the vocabulary in [REST](API_CONTRACT.md).

- Constraints = {diet?:Diet,exclude_allergens?:string[],max_total?:int,min_spice?:int,max_spice?:int,max_eta_minutes?:int}. Diet enumerated in REST. Combine with persisted constraints by intersection, never weaken via omission. Spice 0..5, positive ETA, nonnegative cap. Natural language “under N” maps to at most N-1 whole rupees.
- Filters = {city?:string,cuisine?:string,query?:string,min_rating?:number,max_price?:int,open_only?:bool,limit?:int,offset?:int,constraints?:Constraints}. Rating 0..5, price nonnegative. Default city from profile and open_only=true. City outside delivery locality is browse-only. Query uses case-insensitive literal restaurant/dish name matching.
- Restaurant = {id:string,name:string,city:string,cuisine:string,rating:number,price_band:int,is_open:bool,open_hours:string,min_price:int|null,eta_minutes:int|null}. Min price and ETA are minima across eligible matching menu items; when both filters apply one dish must satisfy both. Restaurant rating filter targets restaurant rating. Retrieve eligible dishes before choosing. Description omitted from model-facing projection.
- Dish = {id:string,restaurant_id:string,name:string,veg_type:"veg"|"egg"|"nonveg",jain_friendly:bool,allergens:string[],spice_level:int,price:int,prep_minutes:int,rating:number,eta_minutes:int|null}.
- Line = {dish_id:string,name:string,quantity:int,unit_price:int,line_total:int,veg_type:"veg"|"egg"|"nonveg",jain_friendly:bool,allergens:string[],spice_level:int}. Cart = {cart_id:string,version:int,restaurant_id:string|null,items:Line[],total:int,currency:"INR",eta_minutes:int|null,constraints:Constraints,applied:Applied,violations:Violation[]}. Applied = {diet: Diet,excluded_allergens:string[],effective_limit:int|null,max_eta_minutes:int|null,min_spice:int|null,max_spice:int|null}; compute the most restrictive effective diet, union exclusions and intersect limits. Violation = {code:string,dish_ids:string[]}. Empty items means total 0.
- Preview = {confirmation_id:string,expires_at:string,cart:Cart,address_label:string,requires_extra_confirmation:bool}. Expiry RFC3339. Order = {order_id:string,restaurant_id:string,items:Line[],total:int,currency:"INR",status:Status,eta_minutes:int,events:Event[]}. Event = {seq:int,status:Status,at:string}. Status = PLACED | ACCEPTED | PREPARING | OUT_FOR_DELIVERY | DELIVERED | CANCELLED.

## Discovery and calls

| Tool | inputSchema (object) | Success outputSchema | Behavior |
|---|---|---|---|
| search_restaurants | Filters | Page<Restaurant> | Apply combined filters to same eligible dish; paged stable restaurant list. |
| get_menu | {restaurant_id:string,query?:string,max_price?:int,min_rating?:number,constraints?:Constraints,limit?:int,offset?:int} | Page<Dish> | Filter by dish rating; default includes eligible menu at requested restaurant, even if closed for browsing. |
| add_to_cart | {dish_id:string,quantity?:int,operation?:"add" or "set" or "remove" or "replace",replacement_dish_id?:string,expected_version?:int,request_id?:string,constraints?:Constraints} | Cart | Default add increments by quantity (default 1). Set requires final quantity 1..99. Remove omits quantity and may resolve invalid profile-changed carts one line at a time. Replace requires target ID, uses old quantity unless specified, merges with existing target atomically. Reject source=target, missing edit line or >99 total units of a line. |
| view_cart | {} | Cart | Reads current authenticated user's cart. |
| preview_order | {expected_version?:int,constraints?:Constraints} | Preview | Tightening constraints persists with version bump before snapshot in same transaction. Reject empty, ineligible or undeliverable cart. |
| place_order | {confirmation_id:string,high_value_ack?:string,request_id?:string} | Order | Requires valid exact preview; normal call sufficient for ordinary external flow. Distinct high-value step described in security. |
| track_order | {order_id:string} or {confirmation_id:string} | Order | Resolve the owned committed order by either unique reference, including after a lost response. Return current state and ordered history; mask foreign IDs. |
| cancel_order | {order_id:string} | Order | PLACED or ACCEPTED only; repeat CANCELLED returns same order; later state conflicts. |

Generate inputSchema and outputSchema from shared Pydantic types with literal enums and additionalProperties=false. Return success object in structuredContent and its serialized JSON as text content. Return business failure as isError=true with text JSON {error:{code,message,details}}; do not substitute an empty success list for an authorization or tool failure. Protocol errors such as malformed JSON-RPC and unknown methods use SDK JSON-RPC errors. HTTP authentication failure is 401 before dispatch; scope failure is 403. Match SDK-negotiated behavior for schema-invalid calls. [MCP tools specification](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)

## Interoperability gate

Get a fresh token per [REST contract](API_CONTRACT.md). Connect Inspector to deployed /mcp with Streamable HTTP and bearer header. Initialize, send initialized notification and list tools. Save negotiated version, schemas and sanitized transcript. For a compatible Bengaluru profile fetch R001, add D0001, view, preview, show total/address, obtain affirmative user input, place, track and cancel before cutoff. Repeat missing/wrong/expired token and cross-user attempts with a second Inspector session. Also run an automated SDK client over real HTTP. Validate all results against discovered schemas. A unit test calling the adapter function directly cannot meet this gate.

## Transport profile

Canonical POST /mcp is served directly at the edge and ASGI mount. Accept /mcp/ as an internal alias preserving method, body and headers, with no HTTP redirect. Prefer stateless Streamable HTTP (no Mcp-Session-Id). Authenticate POST, GET and DELETE before dispatch or method handling. Unsupported optional streams/session deletion return 405. Allow absent Origin for native clients with a valid bearer. When present, require an exact trusted scheme/host/port, reject null or unknown origins with 403. Configure the actual Inspector origin for the test environment. Do not trust arbitrary forwarded host headers.

If the pinned SDK requires stateful mode, bind each server-generated session to issuer, subject, channel and scopes on initialization, verify binding on every request, return 404 for unknown/foreign sessions and destroy state on authenticated DELETE, idle timeout or expiry. Close active streams at token expiry and require a fresh authenticated initialization. Verify protocol version headers, initialize/initialized, JSON/SSE Accept negotiation, no redirects, expiry and two simultaneous users through the deployed proxy with Inspector and an independent HTTP client. Lock the official Python SDK release in P2 after checking its supported negotiation against the target 2025-11-25 protocol and Inspector version; record actual versions and captured results. [MCP transport specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)

## Optional tools

The eight mandatory names and their basic arguments remain available. Additional tools use the same typed output conventions and shared service.

| Tool | Input | Output |
|---|---|---|
| update_cart_budget | {expected_version:int,new_default_limit:int,ack?:string} | ActionResult |
| revise_cart_constraints | {expected_version:int,patch:Revision,ack?:string} | ActionResult |
| search_dishes | {quantity:int,filters?:Filters,replacing_dish_id?:string,cursor?:string} | {items:[{dish:Dish,projected_total:int,projected_eta_minutes:int}],next_cursor:string|null,cart_version:int} |

Revision permits only max_total, max_eta_minutes, min_spice and max_spice. Omission preserves a value, explicit null removes that request-level bound. Validate the complete proposal and forbid empty patches, negative caps and inverted bounds. ActionResult is a discriminated union: {state:"challenge",purpose:"default_override"|"constraint_revision",proposal:object,cart_version:int,expires_at:string,ack:string} or {state:"applied",cart:Cart}. Proposal contains exactly the requested new_default_limit or patch. First call shows the exact change and returns a single-use challenge. External client asks the user, then repeats identical arguments plus ack. Validate subject, channel, purpose, canonical proposal, version and five-minute expiry under lock. Recompute eligibility before applying. Incompatible lines/basket return CART_INCOMPATIBLE with dish IDs and reasons; preserve state and let the user edit or revise. Apply advances version and revokes previews/other challenges. Default override never removes an explicit cap. Genie uses the same command to propose changes, but final authorization and commit occur through the independently authenticated browser action in the [REST contract](API_CONTRACT.md). Delegated credentials cannot acknowledge.

search_dishes ranks the full eligible set server-side before taking a page. Include existing cart quantities, remove the proposed source line for a swap, merge target quantity, enforce one restaurant, profile/request restrictions, open flag, full total, spice and combined prep+travel ETA. Replacement requires an existing source and a distinct target; merged line quantity cannot exceed 99. Reject infeasible candidates before deterministic ordering as in [agent design](AGENT_DESIGN.md). Use filters.limit, reject offset for this tool. The cursor is a top-level opaque token signed with the validated `MCP_CURSOR_SIGNING_KEY`; it binds principal, normalized filters, quantity, replacement source, cart/profile/address version, catalogue revision and the complete last ranking tuple ending in dish ID. Invalidate on dependency change and validate size, encoding, signature and every decoded field. No valid address for delivery ranking → ADDRESS_REQUIRED. Continue from next_cursor only when needed.

## Placement wire examples

Illustrative external client messages. IDs and timestamps stand for server values. A fresh approved preview at or below INR 2,000 needs only its confirmation_id. Success includes structuredContent conforming to Order and the same JSON as text.

```json
{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"place_order","arguments":{"confirmation_id":"preview_A"}}}
```
```json
{"jsonrpc":"2.0","id":1,"result":{"isError":false,"structuredContent":{"order_id":"ord_A","restaurant_id":"R001","items":[{"dish_id":"D0001","name":"Mysore Masala Dosa","quantity":1,"unit_price":343,"line_total":343,"veg_type":"veg","jain_friendly":false,"allergens":[],"spice_level":4}],"total":343,"currency":"INR","status":"PLACED","eta_minutes":18,"events":[{"seq":1,"status":"PLACED","at":"2026-12-22T08:01:00Z"}]},"content":[{"type":"text","text":"{\"order_id\":\"ord_A\",\"restaurant_id\":\"R001\",\"items\":[{\"dish_id\":\"D0001\",\"name\":\"Mysore Masala Dosa\",\"quantity\":1,\"unit_price\":343,\"line_total\":343,\"veg_type\":\"veg\",\"jain_friendly\":false,\"allergens\":[],\"spice_level\":4}],\"total\":343,\"currency\":\"INR\",\"status\":\"PLACED\",\"eta_minutes\":18,\"events\":[{\"seq\":1,\"status\":\"PLACED\",\"at\":\"2026-12-22T08:01:00Z\"}]}"}]}}
```

For INR 2,058 the first call records an external first-stage assertion and returns a tool error. The opaque acknowledgment expires at the preview deadline. Its text content is parseable JSON. Error details are never returned as a successful Order.

```json
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"place_order","arguments":{"confirmation_id":"preview_B"}}}
```
```json
{"jsonrpc":"2.0","id":2,"result":{"isError":true,"content":[{"type":"text","text":"{\"error\":{\"code\":\"HIGH_VALUE_CONFIRMATION_REQUIRED\",\"message\":\"Ask again before placing this INR 2058 order.\",\"details\":{\"high_value_ack\":\"opaque_B\",\"expires_at\":\"2026-12-22T08:05:00Z\",\"total\":2058,\"currency\":\"INR\",\"next_action\":\"show_total_and_request_second_yes\"}}}"}]}}
```

Only after a second affirmative action does the external client submit:

```json
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"place_order","arguments":{"confirmation_id":"preview_B","high_value_ack":"opaque_B","request_id":"place_42"}}}
```
```json
{"jsonrpc":"2.0","id":3,"result":{"isError":false,"structuredContent":{"order_id":"ord_B","restaurant_id":"R001","items":[{"dish_id":"D0001","name":"Mysore Masala Dosa","quantity":6,"unit_price":343,"line_total":2058,"veg_type":"veg","jain_friendly":false,"allergens":[],"spice_level":4}],"total":2058,"currency":"INR","status":"PLACED","eta_minutes":18,"events":[{"seq":1,"status":"PLACED","at":"2026-12-22T08:01:00Z"}]},"content":[{"type":"text","text":"{\"order_id\":\"ord_B\",\"restaurant_id\":\"R001\",\"items\":[{\"dish_id\":\"D0001\",\"name\":\"Mysore Masala Dosa\",\"quantity\":6,\"unit_price\":343,\"line_total\":2058,\"veg_type\":\"veg\",\"jain_friendly\":false,\"allergens\":[],\"spice_level\":4}],\"total\":2058,\"currency\":\"INR\",\"status\":\"PLACED\",\"eta_minutes\":18,\"events\":[{\"seq\":1,\"status\":\"PLACED\",\"at\":\"2026-12-22T08:01:00Z\"}]}"}]}}
```

Duplicate first attempts rotate the pending acknowledgment under lock and return the same challenge shape with the same deadline. Only the latest token works. Wrong or superseded acknowledgment → ACK_INVALID; expired → ACK_EXPIRED (preview again); consumed preview or reused acknowledgment with a new request → CONFIRMATION_INVALID. Wrong owner returns NOT_FOUND. All use isError=true and the JSON error text envelope. No duplicate advances the order. A retry with the exact successful request_id, arguments and principal/channel returns its recorded order; different arguments for that key → REQUEST_ID_CONFLICT. Without a key use track_order with the same confirmation_id to recover the unique committed result, including after preview expiry. No new preview or placement is needed to recover. Genie uses interactive approvals for both stages.

For delegated proposals the challenge result carries the proposal and expiry for display; the returned ack has no redemption privilege on a delegated credential. Only the independent browser session receives a usable interactive action nonce. For profile edits compare the server-derived Applied and violations fields before planning further mutations.
