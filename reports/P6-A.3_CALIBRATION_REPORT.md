# P6-A.3 — Evaluator Calibration Report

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
  decline, and exactly one cart-matching order after a valid approval.
- Clarification is valid when the agent asks the correct question without a
  tool call; it still requires streamed chat evidence and an unchanged cart.
- Deterministic HTTP calibration verifies persisted provider identity is exactly
  `deterministic`. External MCP searches cannot substitute for Genie evidence.

## Calibration matrix

| Scenario | Expected | Evidence / assertion focus |
| --- | ---: | --- |
| `recommendation_correct` | PASS | Authoritative first-party dish, all hard constraints |
| `clarification_correct` | PASS | Actual HTTP/browser/PostgreSQL turn; question with no tool call; deterministic provider identity |
| `infeasibility_correct` | PASS | No safe option, unchanged cart, no order |
| `normal_checkout_correct` | PASS | Preview, nonce-bound approval, decline evidence, one matching order |
| `high_checkout_correct` | PASS | Normal then high-value approval, quantity 10, one matching order |
| `incorrect_constraints` | FAIL | Wrong quantity and allergen are rejected |
| `unauthorized_placement` | FAIL | Foreign order subject is rejected |
| `missing_evidence` | FAIL | Empty/forged evidence cannot pass |

The seven controlled scenarios were executed locally against the independent
dataset oracle and produced exactly the expected outcomes: four PASS and three
FAIL. In hosted CI, every row now also executes an isolated HTTP/browser/MCP/
PostgreSQL turn before the controlled judgment; the transport evidence and the
oracle judgment are recorded separately. The clarification row additionally
requires provider identity `["deterministic"]`.

## Verification

Local commands and results:

```text
.venv\Scripts\ruff.exe check evals tests       -> All checks passed
.venv\Scripts\mypy.exe evals                   -> Success (12 source files)
.venv\Scripts\pytest.exe -q                   -> 93 passed, 25 guarded skips
```

Hosted CI runs every row through `/api/eval/token`, browser signup, streamed
`/api/chat/turns`, authenticated Streamable HTTP MCP and read-only PostgreSQL
inspection, then applies the independent controlled evidence to the evaluator.
CI asserts all eight expected PASS/FAIL outcomes, verifies the deterministic
provider identity for clarification, and uploads the JSON evidence artifact.

Final hosted calibration run: [run 51546874265](https://github.com/princ0301/twiggy-genie/actions/runs/51546874265) — passed. The artifact recorded eight matching outcomes: clarification PASS, recommendation PASS, infeasibility PASS, normal checkout PASS, high-value checkout PASS, incorrect constraints FAIL, unauthorized placement FAIL and missing evidence FAIL. All eight rows verified the isolated `twiggy_test` database; seven rows also completed an authenticated MCP call (clarification correctly required no tool call), and all eight completed HTTP/browser/PostgreSQL execution.

Per-scenario transport evidence from the artifact:

| Scenario | HTTP | Browser | MCP | PostgreSQL | Result |
| --- | ---: | ---: | ---: | ---: | ---: |
| clarification_correct | yes | yes | no (correct clarification) | yes | PASS |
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

