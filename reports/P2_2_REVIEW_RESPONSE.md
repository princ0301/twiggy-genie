# P2.2 senior review response

This matrix records the corrective action for each remaining live-audit
finding. P2.2 stops at the hardened P2 foundation.

| Finding | Root cause | Fix and regression test | Actual result / limitation |
|---|---|---|---|
| 1 | P2.1 guarded only one PostgreSQL test and allowed other fixtures/CLI paths to connect first. | Central no-connection guard, guarded engine helper, Alembic/seed hooks and fixture calls; mocked unsafe-DSN and query-parameter identity-override tests. | Passed locally and in hosted CI; Supabase, remote and identity-overridden targets are rejected before `create_engine`. |
| 2 | `0002` downgrade removed an orders unique constraint while a preference-memory FK still depended on its index. | Reordered hardening downgrade and foundation table drops; CI exercises `0001` and head in both directions. | Local fresh/from-`0001`/downgrade/re-upgrade passed. |
| 3 | Child issuance checked only the member user, not the persisted parent session, and child lifetime was independently calculated. | Lock parent session, reject revoked/expired parent, cap expiry, validate parent on every child decode. | Actual child token becomes invalid after cookie logout; concurrent ordering is serialized by parent row lock. |
| 4 | MCP hosts were inferred from CORS origins, coupling frontend and backend policy. | Explicit `MCP_ALLOWED_HOSTS` feeds SDK transport security; public backend/frontend host test added. | Official SDK transport passed with distinct hosts; deployment must configure the real API hostname. |
| 5 | Runtime role had broad DML and role template revoked unrelated `public` schema privileges. | Catalogue SELECT-only grants, scoped role grants/defaults, removed global public-schema revoke, permission tests. | Local restricted-role test passed; Supabase grants remain a deployment gate. |
| 6 | First `X-Forwarded-For` value was trusted without validating the chain. | IP parsing and trusted-chain validation; fallback to peer for malformed/ambiguous values. | Regression tests passed; proxy topology must still be configured correctly in deployment. |
| 7 | Body middleware relied on downstream parsing for chunked requests and OpenAPI omitted common error responses. | Bounded pre-parser buffering, common ProblemResponse OpenAPI entries, and an HTTPException handler that preserves relevant headers. | Content-Length, streamed overflow, OpenAPI and actual HTTPException/header tests passed. |
| 8 | CI only ran on `main` pushes/PRs and P2.1 had no PR evidence. | P2.2 branch is open in [PR #1](https://github.com/princ0301/twiggy-genie/pull/1) into `main`; CI includes all requested backend/frontend/database gates, including frontend lint. | [Hosted CI run 7](https://github.com/princ0301/twiggy-genie/actions/runs/51042367010) passed successfully. The PR is not merged and P3 was not started. |

