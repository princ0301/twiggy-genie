# Genie conversation and ordering

## State and transitions

Persist thread owner, turn sequence, selected address reference, last explicit constraints with turn provenance, unresolved fields, candidate dish/restaurant IDs, most recent line referent, last observed cart version and phase (discovering, editing, awaiting_yes, awaiting_high_yes, placed). Store server-only preview handle and expiry separately from model history; discard on edit. Source cart, status and totals from MCP on resume. Authorize thread before loading checkpoint. Serialize overlapping turns, deduplicate incoming request_id and reconcile after interruption.

```mermaid
flowchart LR
  Turn --> Extract[Extract constraints and referents]
  Extract -->|missing or conflicting| Ask[Ask one question]
  Extract -->|grounded| Find[Search eligible dishes]
  Find -->|no feasible match| Explain[Explain or offer eligible alternatives]
  Find -->|chosen| Edit[Add or edit cart via MCP]
  Edit --> Preview[Preview exact cart]
  Preview --> Wait[Wait for user action]
  Wait -->|edit| Edit
  Wait -->|high total and first yes| Again[Ask again with total]
  Again -->|second action| Place
  Wait -->|approved standard total| Place[Place via MCP]
  Place --> Track[Track or cancel by order ID]
```

## Extraction and selection

Parse a turn into intent enum, reference to prior selection, quantity, diet, excluded allergens, cuisine, target dish, strict/inclusive total cap, spice bounds, ETA bound and soft preferences. Require typed fields and supporting user text spans for new hard constraints. Use deterministic number, currency, negation and allergen normalization; detect disagreements with provider output. Normalize “non-veg” to nonveg and “no peanuts” to peanut exclusion. Proposed “spicy” minimum 4/5, “less spicy” strictly below original level. Surface assumptions with preview. Unresolved units, negation, address, conflicting constraints or unknown allergens block writes; ask the single question that resolves the next blocking decision. Never infer health permissions from previous orders. If addressed ambiguously (“something nice”), ask for cuisine or meal preference. “Make it two” means set the last unambiguous line to 2; without one, ask which dish.

Use search_dishes for cross-restaurant meal requests. The server filters every matching local dish against the projected basket before ranking. Filter hard bounds before ranking. For quantities compare full cart cost and combined ETA, not displayed minimums. ETA = maximum prep time among lines plus ceil(60 × Haversine km / 20 km/h), earth radius 6371 km. The speed and parallel prep assumption are proposed simulator constants. Missing destination gives null ETA in browsing and blocks ETA claims and checkout. Stable score order: exact requested name/variant, explicit cuisine match, optional preference-memory/time-of-day match, rating descending, ETA ascending, price ascending, ID ascending. Exact named requests without a match require consent to substitution. An alternative must meet every current hard constraint. Explain the limiting constraint and wait if no feasible choice.

## Tools and user control

- Restaurant browsing → search_restaurants; cross-restaurant meal selection → search_dishes; use returned IDs. Exact known restaurant → get_menu. “My usual” reads owner-scoped delivered-item suggestions in session context and validates via menu. No access to another user's candidates.
- Add/set/remove/replace → view_cart if stale, then add_to_cart with operation, version, constraints and unique request_id. A milder swap uses same restaurant, strictly lower spice and all restrictions. If grounded and authorized, replace atomically; ambiguous alternatives prompt one selection. Show resulting cart.
- Checkout → preview_order and render backend summary. Await **new** user input. Graph may propose place_order only after session-bound approval; service independently enforces it. For over INR 2,000 require second interactive action. Edits reset approval. A “no” revokes preview and leaves cart editable. [Approval design](SECURITY.md)
- “Where is it?” or “cancel” → resolve owned order from context, clarify if ambiguous, use track_order or cancel_order. Push sequenced lifecycle changes into chat independently of model turns.

## Failure recovery

Schema-invalid proposed call gets one bounded repair with safe error details. Tool policy denial returns explanation and eligible alternatives; never retry by dropping fields. Version conflict triggers view_cart and reconciliation before asking user to reconfirm. Expiry requires a new preview. If connection drops after placement, retry with the saved identical placement request_id and arguments, or call track_order with the saved confirmation_id before suggesting another checkout. Bound each turn to 12 tool calls and one repair; stop with current cart on exhaustion. Trace names, sanitized arguments, IDs, elapsed time and outcome to UI. Suppress tokens, address text, approval handles and raw provider reasoning. Stream provider text as provisional until backend validation; release recommendations/checkout claims only after validating IDs, eligibility and commit results.

## Turn limits, revision and mobile approval

Persist the active request-level bounds separately from profile facts, cart_version, pending action purpose/proposal/expiry, search cursor and placement request_id. A deliberate change to budget, ETA or spice creates a revise_cart_constraints proposal. A default override uses update_cart_budget. Present its scope and amount to the interactive user; only the authenticated browser can commit for Genie. Retain compatible cart lines. On incompatible items show reasons and ask which edit the user wants. A profile change supersedes stale checkpoints. Render authoritative dietary flags, declared allergens, spice and all applied limits on cart and preview. Empty allergen list means “none listed”; the catalogue gives no cross-contact assurance.

Request one ranked page with quantity and optional swap source. The best eligible candidate can be on any menu. Fetch another page only to satisfy a selection question. If the optional search is unavailable, use mandatory tools with pagination and a saved cursor; state when search is incomplete. Within the 12-call limit reserve calls for mutation and preview. Never report “no eligible match” unless the complete filtered result is empty. Invalidate a cursor after a profile/cart/catalogue change.

Proposed model deadlines: 20 seconds without a first token, 45 seconds per model call and 90 seconds per turn. Propagate cancellation to the provider and stop dispatching new tools. Record usage observed even for aborted calls. Cancel or timeout before commit leaves pending actions unapproved; if a write may have reached the server, reconcile from its receipt/current cart or matching order before allowing a retry. A disconnected stream resumes by turn and sequence. No automatic placement following reconnect.

## P5.1 correctness and provider hardening

Provider responses are parsed into strict `AgentIntent` values with bounded
quantities, validated allergens, numeric normalization and supporting evidence.
Known compatibility aliases are canonicalized only at the boundary; arbitrary
fields are rejected. Groq `openai/gpt-oss-120b` uses hidden reasoning, bounded
timeouts, one schema-repair attempt and one retry for eligible 429/5xx errors.
Usage, latency, retries and validation failures are sanitized telemetry.

Set, add-more, remove and replacement are distinct operations. References use a
named line, the persisted last unambiguous dish, or a single cart line; multiple
matches ask one focused question. A less-spicy replacement passes the existing
source as `dish_id`, the eligible target as `replacement_dish_id`, preserves its
quantity unless explicitly changed and requires strictly lower spice.

Decline is authoritative: the browser endpoint revokes the confirmation,
deletes pending challenges and Genie approvals, clears the checkpoint and leaves
the cart editable. Turn request IDs are durably reserved with a digest and
execution status before dispatch; duplicate payloads replay/resume and conflicts
are rejected.

At 320 CSS pixels and with text enlarged, verify that line quantities, restrictions, total, address, expiry and both approval stages are readable and reachable. Test touch targets, keyboard activation, visible focus, screen-reader names/status announcements and no horizontal scrolling. Announce preview expiry once, disable Yes locally, retain the cart and offer a fresh preview. Server time is authoritative even if a device clock lags.
