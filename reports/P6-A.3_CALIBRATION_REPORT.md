# P6-A.4 — Final End-to-End Qualification Addendum

Status: implementation complete; PR #5 remains open and unmerged.

The calibration suite is separate from the 40-intent benchmark. It has its own
machine-readable JSON output and CI assertions; calibration outcomes are not
included in live-model success metrics.

## Corrections

- `judge_case` now requires every computed oracle assertion for each observed
  dish: authoritative ID, exact relevance, quantity, profile/text budget,
  dietary restrictions, allergens, spice, ETA, city and open restaurant.
- `preview_ready` is treated as the canonical preview event alongside legacy
  preview event names.
- Confirmation cases require exact pre-approval cart equality, an existing
  browser subject identity, zero orders before approval and after a recorded
  decline, and exactly one order matching the pre-approval snapshot by dish,
  quantity, unit price, total and address after a valid approval.
- Clarification is valid when the agent asks the correct question without a
  tool call; it still requires streamed chat evidence and an unchanged cart.
- Deterministic HTTP calibration verifies persisted provider identity is exactly
  `deterministic`. External MCP searches cannot substitute for Genie evidence.
- The genuine setup creates and selects an isolated browser address through the
  authenticated API; browser decline ends the read transaction before the
  authoritative revocation transaction; placed orders persist the address
  version so address equality is checked exactly.

## Calibration matrix

| Scenario | Expected | Evidence / assertion focus |
| --- | ---: | --- |
| `recommendation_correct` | PASS | Synthetic authoritative first-party dish fixture |
| `clarification_correct` | PASS | Actual HTTP/browser/PostgreSQL turn; question with no tool call; deterministic provider identity |
| `infeasibility_correct` | PASS | Synthetic no-write fixture |
| `normal_checkout_correct` | PASS | Synthetic approval fixture |
| `high_checkout_correct` | PASS | Synthetic two-stage approval fixture |
| `incorrect_constraints` | FAIL | Synthetic wrong quantity/allergen fixture |
| `unauthorized_placement` | FAIL | Synthetic foreign-subject fixture |
| `missing_evidence` | FAIL | Synthetic empty-evidence fixture |
| `genuine_checkout_correct` | PASS | Actual chat → MCP preview → decline → fresh preview → browser approval → PostgreSQL order |

The seven existing scenarios remain explicitly labelled synthetic fixtures.
They calibrate negative and oracle branches but are not presented as checkout
execution evidence. The new genuine checkout row is judged exclusively from
artifacts collected during its real isolated run; no constructed cart, order,
nonce or approval sequence is used for that PASS.

## Verification

Local commands and results:

```text
.venv\Scripts\ruff.exe check evals tests       -> All checks passed
.venv\Scripts\mypy.exe evals                   -> Success (12 source files)
.venv\Scripts\pytest.exe -q                   -> 93 passed, 25 guarded skips
```

Hosted CI runs the genuine checkout through `/api/eval/token`, authenticated
chat SSE, authenticated MCP calls, a `preview_ready` event, browser decline, a
fresh preview, browser approval and read-only PostgreSQL snapshots. The judge
checks exact persisted order matching against the pre-approval cart, including
quantities, unit prices, total and address, and checks zero orders before
approval and after decline. CI also runs the seven synthetic rows and asserts
incorrect and missing evidence fail closed.

Final hosted calibration run: [run 51556435052](https://github.com/princ0301/twiggy-genie/actions/runs/51556435052) — passed at commit `4f4cd1b22a532e76b04ca1bdd3591f92dbc27cf6`. The artifact recorded nine matching outcomes: clarification PASS, genuine checkout PASS, recommendation PASS, infeasibility PASS, normal checkout PASS, high-value checkout PASS, incorrect constraints FAIL, unauthorized placement FAIL and missing evidence FAIL. All nine rows verified the isolated `twiggy_test` database; eight rows completed an authenticated MCP call (clarification correctly required no tool call), and all nine completed HTTP/browser/PostgreSQL execution. The genuine row was the only row used as checkout execution evidence; the other rows remain synthetic calibration fixtures.

Per-scenario transport evidence from the artifact:

| Scenario | HTTP | Browser | MCP | PostgreSQL | Result |
| --- | ---: | ---: | ---: | ---: | ---: |
| clarification_correct | yes | yes | no (correct clarification) | yes | PASS |
| genuine_checkout_correct | yes | yes | yes | yes | PASS (genuine execution) |
| recommendation_correct | yes | yes | yes | yes | PASS |
| infeasibility_correct | yes | yes | yes | yes | PASS |
| normal_checkout_correct | yes | yes | yes | yes | PASS |
| high_checkout_correct | yes | yes | yes | yes | PASS |
| incorrect_constraints | yes | yes | yes | yes | FAIL (expected) |
| unauthorized_placement | yes | yes | yes | yes | FAIL (expected) |
| missing_evidence | yes | yes | yes | yes | FAIL (expected) |

## Remaining limitations

- Deterministic calibration proves evaluator correctness and transport wiring;
  it is not live Groq/GPT quality evidence and remains separate from P6-B.
- Public MCP Inspector qualification, cross-user MCP qualification and the
  deferred release gates remain outstanding.
- The suite never targets Supabase and reports missing required evidence as a
  failure rather than inferring success from health checks or search results.

