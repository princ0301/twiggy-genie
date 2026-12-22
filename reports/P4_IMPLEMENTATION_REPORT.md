# P4 implementation report — remote authenticated MCP commerce tools

Branch: `p4-mcp-commerce-tools`  
Base: approved P3 merge `0449947a9f5b68275566dc9dd725234f61400cff`

## Delivered

- Mounted the official Python MCP SDK Streamable HTTP transport at `/mcp` and
  `/mcp/` without redirects. Authentication, issuer/audience/scope checks,
  independent Origin policy and SDK Host/DNS-rebinding checks remain in the
  transport wrapper.
- Added the eight mandatory tools and the three approved extensions in
  `backend/mcp_tools.py`. They use the existing commerce service functions and
  never expose a database handle to a client, model or frontend.
- Added strict Pydantic-generated input/output schemas with
  `additionalProperties: false`, literal status/operation enums, inclusive
  bounds, structured output and equivalent JSON text output.
- Added opaque, HMAC-protected search cursors bound to user, query and cart
  version. Mandatory catalogue pages retain the contract's `next_offset`;
  `search_dishes` uses the required cursor and rejects offset injection.
- Preserved catalogue redaction and owner/session checks from the commerce
  service. Business failures are JSON error envelopes with `isError=true`;
  transport authentication failures use the same envelope and retain status
  headers.
- Added contract and SDK HTTP coverage, including discovery of all 11 tools,
  cart/preview/place/track/cancel flow, unknown-field rejection and business
  error envelope regression coverage.

## Verification run

Commands run on the implementation branch:

```text
python -m ruff check backend tests scripts       PASS
python -m mypy backend                            PASS
python -m pytest -q --basetemp=E:\twiggy-genie\.tmppytest
  53 passed, 18 skipped (local TEST_DATABASE_URL/role database unavailable)
pnpm --dir apps/web lint                           PASS
pnpm --dir apps/web typecheck                      PASS
pnpm --dir apps/web build                          PASS
```

The PostgreSQL skips are expected for this workstation because no disposable
PostgreSQL URL was configured. CI is required to run the guarded database,
migration, restricted-role and official SDK HTTP suites; no destructive test
was run against Supabase.

## Interoperability evidence

The automated official Python SDK suite is the reproducible transport evidence.
Inspector against a deployed public HTTPS backend was not available from this
workstation, so no public Inspector transcript is claimed. See
`reports/P4_MCP_INTEROPERABILITY_REPORT.md` for the exact limitation and the
remaining pre-release smoke command.

## Remaining limitations

- A deployment-specific Inspector transcript and public HTTPS Host/Origin smoke
  remain required before release.
- Local PostgreSQL acceptance, migration downgrade/re-upgrade, role tests and
  coverage numbers must be confirmed by hosted CI.
- Genie, frontend chat, MCP OAuth discovery, SSE tracking and all P5 work remain
  out of scope.

## Hosted CI evidence

The first hosted run for commit `59ca77fe7da2c66d1b3ca936d7ebbc9c1f22b88e`
passed: [GitHub Actions run 51136149517](https://github.com/princ0301/twiggy-genie/actions/runs/51136149517).
The backend job ran 70 tests with no unexpected skips, reached 85% overall
coverage, and reported 83% for `backend/commerce.py` and 75% for the new MCP
adapter. The restricted-role test passed. The frontend lint, typecheck and
production build all passed.

This report update is pushed as a follow-up documentation commit; the hosted
run for that final commit is the authoritative check for merge review.
