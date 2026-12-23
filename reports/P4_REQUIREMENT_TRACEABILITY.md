# P4/P4.1 requirement traceability

| Requirement | Implementation | Evidence |
|---|---|---|
| Authenticated `/mcp` Streamable HTTP | `backend/mcp_server.py`; bearer principal is attached before SDK dispatch | `tests/test_api_smoke.py`, `tests/test_mcp_transport.py` |
| Independent Origin and Host policy | `ALLOWED_ORIGINS` is checked by wrapper; `MCP_ALLOWED_HOSTS` configures SDK transport security | transport configuration and guarded HTTP suite |
| Eight mandatory tools | `backend/mcp_tools.py` registers exact names and delegates to `backend.commerce` | `tests/test_p4_mcp_contract.py`; official SDK discovery |
| Three approved extensions | `search_dishes`, `update_cart_budget`, `revise_cart_constraints` | contract schema test and service delegation |
| Typed strict schemas | Pydantic models plus post-registration `extra="forbid"` | contract test checks every schema and unknown-field call |
| Structured and text success output | SDK structured output models (`CartView`, `PreviewView`, `OrderView`, typed pages) | official SDK HTTP suite |
| Business error envelope | ToolError prefix normalization and transport `_json_error` details object | error-envelope regression tests |
| Shared backend authority | Adapter only opens service sessions; no SQL/table/model writes in MCP module | architecture review and source inspection |
| Redaction / prompt-injection resistance | Existing `RestaurantView`/`DishView` projections omit descriptions | SDK catalogue assertions and service policy tests |
| Pagination | `next_offset` for mandatory pages; HMAC cursor bound to user/query/cart version for dish search | contract schemas and cursor tests |
| Commerce lifecycle and ownership | Existing preview, placement, tracking and cancellation service invariants reused unchanged | guarded PostgreSQL acceptance and P3 regression suite |
| Interoperability | Official Python SDK HTTP client test; Inspector evidence is deployment-gated | `reports/P4_MCP_INTEROPERABILITY_REPORT.md` |
| Scope boundary | No Genie, frontend, OAuth provider or P5 work | branch diff and report limitations |
| P4-R01 flat search | `search_restaurants` exposes approved flat Filters properties; frozen fixture rejects nested `filters` | `tests/test_p4_mcp_contract.py` |
| P4-R02 quantity omission | `CartItemInput.quantity=None` preserves omitted versus explicit quantity and service applies operation-specific defaults | replace quantity regression and persisted CartItem assertion |
| P4-R03/R04/R05 keyset cursor | HMAC v1 cursor binds principal, normalized request, quantity, replacement, cart/profile/catalogue versions and full ranking tuple | cursor tamper/foreign/filter tests; guarded SDK search |
| P4-R07 sanitization | Unexpected exceptions map to `INTERNAL_ERROR`; domain and schema errors remain distinguishable | contract error tests and SDK calls |
| P4-R06 real HTTP | Uvicorn TCP listener plus official SDK test; all 11 tools and schema/text equivalence in ASGI suite | `tests/test_mcp_transport.py` |
| P4.2-A1 operation-aware quantity | Shared CartItemInput rejects omitted set quantity while preserving add/remove/replace omission semantics | `test_set_requires_explicit_quantity_before_any_cart_mutation`; service quantity tests |
| P4.2-A2/A3 projected replacement parity | Search validates source/target, merged quantity, restaurant, address and complete basket; replace does not require source eligibility | replacement projection and incompatible-source tests |
| P4.2-B1/B2 snapshot and cursor dependencies | Canonical catalogue revision includes eligibility/ETA/allergens; repeatable-read PostgreSQL search binds address identity/version | catalogue revision and guarded cursor acceptance |
| P4.2-D proposal/error contract | Challenge returns locked cart version; verified domain envelopes only are prefix-normalized and unexpected output errors are sanitized | MCP contract/error tests and SDK output assertions |
| P4.2-E official SDK lifecycle | Real TCP official SDK exercises all 11 tools and persisted order/receipt assertions | `tests/test_mcp_transport.py` |
| P4.2.1 lifecycle deadlines | Worker schedules the upcoming destination deadline from immutable preparation/travel snapshots; persisted event timestamps are checked at boundaries and during catch-up | `test_worker_persists_each_lifecycle_deadline_and_event_timestamp`; `reports/P4.2.1_LIFECYCLE_CORRECTION.md` |

## CI evidence

Prior hosted run [51136149517](https://github.com/princ0301/twiggy-genie/actions/runs/51136149517)
passed for implementation commit `59ca77fe7da2c66d1b3ca936d7ebbc9c1f22b88e`:
70 backend tests, 85% overall coverage, 83% commerce coverage, restricted-role
verification, frontend lint/typecheck/build and migration downgrade/re-upgrade.
Final implementation commit [`8824df2`](https://github.com/princ0301/twiggy-genie/commit/8824df2a29223a86bb942bb2d271b79f35e72028)
was verified by hosted [CI run 51145022621](https://github.com/princ0301/twiggy-genie/actions/runs/51145022621):
74 backend tests passed, backend coverage was 87%, migrations passed downgrade
and re-upgrade verification, restricted-role verification passed, and frontend
lint/typecheck/build passed. Local database tests were not substituted with
fabricated results, and Supabase was never used as a destructive target.

P4.2 implementation commit [`7f99443`](https://github.com/princ0301/twiggy-genie/commit/7f99443e5aead96b9af23f25083b0983b99a3a42)
was verified by hosted [CI run 51149784551](https://github.com/princ0301/twiggy-genie/actions/runs/51149784551):
81 backend tests passed, backend coverage was 87%, guarded PostgreSQL/SDK
acceptance, migrations and restricted-role checks passed, and frontend checks
passed. The subsequent report-only commit was also verified by
[CI run 51150318291](https://github.com/princ0301/twiggy-genie/actions/runs/51150318291).

P4.2.1 worker correction commit [`7b495f5`](https://github.com/princ0301/twiggy-genie/commit/7b495f50bfb916cab15fe37a808fc3088f3f40d7)
was verified by [CI run 51339019575](https://github.com/princ0301/twiggy-genie/actions/runs/51339019575):
82 backend tests passed, coverage was 87%, and the restricted-role, migration,
real HTTP SDK and frontend checks passed.
