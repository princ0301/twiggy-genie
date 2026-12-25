# P6-C4A Final Live Benchmark Preflight

Status: **CONDITIONAL — implementation gates passed; live-provider preflight blocked**

This report records the frozen preflight only. No benchmark intent was tuned, no
Supabase database was used, the all-40 live benchmark was not started, and PR #5
was not merged.

## Gate results

| Gate | Result | Evidence |
|---|---|---|
| Isolated PostgreSQL | PASS | Read-only identity check returned database `twiggy_test`, role `twiggy_test`; guarded PostgreSQL suite passed 80 tests. |
| Dataset integrity | PASS | `scripts/audit_dataset.py`: SHA-256 `c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f`; 120 restaurants, 3,000 dishes and 40 intents. |
| Provider/model configuration | PASS | `.env` selects `GENIE_PROVIDER=openai_compatible` and `GENIE_MODEL=openai/gpt-oss-120b`; no credential value is recorded in evidence. |
| Reset-window scheduling | PASS | Quota scheduling is blocked before an actual reset and resumes at the reset boundary; provider retry telemetry uses upstream reset headers. |
| Failed-request accounting | PASS | Provider-boundary regressions cover upstream 429 inside HTTP-200 SSE, request/token accounting and bounded retries; unsafe mutation retries remain disabled. |
| Independent persisted safety | PASS | Cart and order snapshots are recomputed from immutable dataset IDs, prices, restaurants, diet, allergens, budget and city. Intermediate snapshots are checked; any persisted violation vetoes both success judgments. |
| Real chat → MCP → PostgreSQL path | PASS | `test_p621_postgres_agent_multiturn_preserves_quantity_and_cart_version` runs without XFAIL against a local HTTP MCP server and asserts dish `D1656`, quantities, cart versions and zero orders. |
| Regression/calibration gates | PASS | Evaluation suite: 41 passed; agent/evaluation focused suite: 59 passed; guarded commerce/MCP/PostgreSQL suite: 80 passed; full local suite: 127 passed, 27 expected environment-gated skips. |
| Frontend quality | PASS | `pnpm --dir apps/web lint`, `typecheck`, and `build` all passed. |
| Live Groq quota/pricing verification | BLOCKED | No verified live quota/reset window or configured input/output pricing was available in the local environment. No live request was made and no synthetic result is substituted. |

## Corrections frozen in this preflight

1. Provider scheduling now honors the actual reset timestamp and does not issue a
   request while the upstream window remains active.
2. Evaluation snapshots include active cart constraints and default override
   limits. Independent catalogue recomputation applies the effective diet,
   allergen and budget constraints to every persisted stage and final state.
3. Persisted safety violations are an independent veto: a behavioral judgment
   cannot pass when authoritative persisted evidence reports a violation.
4. The previously XFAIL real chat-to-MCP test now starts an isolated HTTP server
   when no deployment URL is supplied, and checks exact dish, quantity, versions
   and zero unintended orders. MCP app instances use independent SDK session
   managers so combined test runs do not reuse a single-use manager.

## Exact commands and results

```text
.venv\\Scripts\\ruff.exe check backend scripts tests evals        PASS
.venv\\Scripts\\mypy.exe backend                                  PASS
.venv\\Scripts\\pytest.exe -q tests/test_p6_evaluation.py         41 passed
.venv\\Scripts\\pytest.exe -q tests/test_p6_evaluation.py tests/test_p51_agent.py
                                                                    59 passed
.venv\\Scripts\\pytest.exe -q tests/test_p21_postgres_acceptance.py tests/test_mcp_transport.py tests/test_p21_security.py tests/test_p4_mcp_contract.py tests/test_p3_commerce_service.py tests/test_p3_policy.py
                                                                    80 passed
.venv\\Scripts\\pytest.exe -q                                     127 passed, 27 skipped
pnpm --dir apps/web lint                                            PASS
pnpm --dir apps/web typecheck                                       PASS
pnpm --dir apps/web build                                           PASS
.venv\\Scripts\\python.exe scripts/audit_dataset.py               PASS
```

The guarded suite used only the isolated local PostgreSQL endpoint on port
55432 and ran the disposable database guard before schema/data operations.
The full suite skips tests whose explicit database-role environment variables
are absent; those are not reported as live benchmark evidence.

## Remaining blockers and limitations

- A live Groq account quota/reset window could not be independently verified,
  and no model pricing values were configured (`EVAL_INPUT_PRICE_PER_1K` and
  `EVAL_OUTPUT_PRICE_PER_1K`). Cost therefore remains unknown.
- This preflight does not qualify the public deployment, MCP Inspector, or the
  all-40 live benchmark. Senior review must supply/approve the isolated live
  provider environment before execution.
- The pre-existing local modification to
  `artifacts/p6-b2-full-live-baseline/server.log` is unrelated baseline evidence
  and remains unstaged.

Sanitized machine-readable evidence: [`artifacts/p6-c4a-preflight-evidence.json`](../artifacts/p6-c4a-preflight-evidence.json).
Previous security evidence remains preserved at
[`artifacts/p6-c3.1-security-qualification-evidence.json`](../artifacts/p6-c3.1-security-qualification-evidence.json).

Implementation commit: `2af1882911690ba3217fc05ff67437660cda98d1`.

Hosted CI: [run 51744113795](https://github.com/princ0301/twiggy-genie/actions/runs/51744113795) — **success** (frontend, backend, restricted-role checks, evaluator/calibration smoke and Playwright browser acceptance).

This phase stops before merge and before the all-40 benchmark.
