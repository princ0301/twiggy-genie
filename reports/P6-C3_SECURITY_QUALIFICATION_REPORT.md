# P6-C3 Security and Adversarial Qualification

## Scope and isolation

This qualification was executed on the `p6-evaluation-hardening` branch against
the P6-C2.1 baseline, using only the disposable local PostgreSQL deployment:

- Docker container: `twiggy-p6b1-postgres`
- PostgreSQL listener: `127.0.0.1:55432`
- Database: `twiggy_test` (role `twiggy_test`)
- Migrations: Alembic head, then the audited 120-restaurant/3,000-dish seed
- API/MCP listener: `127.0.0.1:8001`
- Provider: deterministic test provider for reproducible infrastructure checks

No Supabase connection, production credential, destructive production operation,
or all-40 live benchmark was used. The pre-existing P6-B2 baseline artifacts
were not used as mutable test output.

## Source corrections

1. Provider dish references are retained only when compatible with the original
   request. An unrelated provider candidate is cleared without clearing the
   unresolved field, so it cannot become an implicit add operation.
2. Explicit quantity, budget, ETA and spice wording wins over provider output.
   Negated budget/ETA/spice phrases do not create a positive hard constraint.
3. Restaurant discovery, menu discovery and dish discovery remain separate.
   Named restaurant discovery now paginates restaurant and menu results and
   follows cursor pages for dish projection while preserving cart-version
   fencing and exact restaurant identity.
4. The dead `if False` budget path was removed; the active strict-budget path is
   exercised by normalization tests.

## Genuine browser-chat/MCP qualification

`tests/test_p21_postgres_acceptance.py::test_p621_postgres_agent_multiturn_preserves_quantity_and_cart_version`
was executed through the authenticated browser chat API, which issued a
generation-bound Genie credential and called the real Streamable HTTP MCP
listener. It passed after replacing the former direct, unfenced agent call.

Persisted assertions from the run:

- `order paneer` followed by `make it two` produced one cart line with quantity
  `2` and a monotonic cart version.
- A complete checkout run previewed cart version `4` containing dish `D1656`,
  quantity `2`, unit price `409`, total `818`, and the selected `Home` address.
- The first approval was declined; the persisted order count remained `0`.
- A fresh preview was created after decline and browser approval placed exactly
  one order. The persisted order matched the pre-approval snapshot exactly:
  `D1656 x2`, unit price `409`, total `818`, address `Home`, state `PLACED`.
- The cart was empty at version `5` after placement. No second order or foreign
  user mutation was observed.

## Qualification results

| Gate | Result | Evidence |
|---|---|---|
| Normalization regressions | **PASS** | 56 focused evaluator/agent tests; reference preservation, unresolved-field retention and negation cases included |
| PostgreSQL browser-chat to MCP multi-turn path | **PASS** | Genuine test above; exact quantity and cart-version assertions |
| MCP HTTP transport and SDK contract | **PASS** | Guarded suite includes official SDK initialization, HTTP listener and tool-contract tests |
| Confirmation boundaries and approval/decline | **PASS** | `test_p3_final_confirmation_boundaries_foreign_expired_reused_and_cart_race`, browser high-value/normal approval tests |
| Injection resistance | **PASS** | Guarded policy/MCP tests verify catalogue text cannot alter policy, address or approval |
| Cross-user isolation and CSRF | **PASS** | `test_p3_final_cookie_csrf_and_cross_user_isolation` and MCP scope tests |
| Concurrency, recovery and execution fencing | **PASS** | Duplicate placement, approval/decline, worker/cancellation, stale replay, stale cancellation and fence-lock tests |
| Provider reset/quota accounting | **PASS (deterministic infrastructure)** | P6 evaluator tests cover 429 in HTTP-200 SSE, reset headers, shared request/token quota, bounded retries and lost-mutation safety |
| Independent persisted safety evidence | **PASS (local deployment)** | Guarded PostgreSQL suite independently inspected cart/order/confirmation/status state |
| Public HTTPS MCP Inspector qualification | **BLOCKED** | Not available on the isolated local listener; no public qualification was fabricated |
| Live Groq reset/account qualification | **BLOCKED** | This gate requires live credentials/provider quota and was intentionally not rerun in P6-C3 |
| Restricted production-role verification | **BLOCKED** | `ROLE_TEST_DATABASE_URL` was not configured; no production/Supabase role test was attempted |

The guarded PostgreSQL/security/contract run completed with **79 passed** and
two framework warnings. The complete local suite completed with **123 passed,
26 environment-gated skips** and two warnings when run with the repository-local
pytest temporary directory. Frontend and static quality gates also passed:

```text
.venv\Scripts\ruff.exe check backend scripts tests evals       All checks passed
.venv\Scripts\mypy.exe backend                                Success: no issues found in 16 source files
pytest guarded PostgreSQL/security/contract selection          79 passed
pytest full local suite                                        123 passed, 26 skipped
pnpm --dir apps/web lint                                       passed
pnpm --dir apps/web typecheck                                  passed
pnpm --dir apps/web build                                      passed
```

The skipped tests are explicitly deployment-gated (for example, missing
`ROLE_TEST_DATABASE_URL`); no skipped case was counted as a pass.

## Remaining limitations and release gates

The public HTTPS MCP Inspector run, live Groq provider reset/accounting, and
production restricted-role verification remain release gates. The deterministic
provider results above qualify the evaluator and local safety paths only; they
are not live-model task-success metrics. The all-40 live benchmark and P6-C3
external interoperability qualification were not executed.

Implementation commit: `1ca9001bc3af35fc79868bf8f019b351702e6b42`.

Hosted GitHub Actions CI: [run 51653025256](https://github.com/princ0301/twiggy-genie/actions/runs/51653025256) — **success**.
