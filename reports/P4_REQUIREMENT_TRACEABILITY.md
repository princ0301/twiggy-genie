# P4 requirement traceability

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

## CI evidence

Hosted run [51136149517](https://github.com/princ0301/twiggy-genie/actions/runs/51136149517)
passed for implementation commit `59ca77fe7da2c66d1b3ca936d7ebbc9c1f22b88e`:
70 backend tests, 85% overall coverage, 83% commerce coverage, restricted-role
verification, frontend lint/typecheck/build and migration downgrade/re-upgrade.
The final documentation commit will receive a second hosted run before merge
review. Local database tests were not substituted with fabricated results, and
Supabase was never used as a destructive target.
