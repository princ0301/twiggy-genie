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
FAIL. The clarification scenario is executed separately through the deployed
HTTP, browser, MCP and PostgreSQL path in CI; its provider identity must be
`["deterministic"]`.

## Verification

Local commands and results:

```text
.venv\Scripts\ruff.exe check evals tests       -> All checks passed
.venv\Scripts\mypy.exe evals                   -> Success (12 source files)
.venv\Scripts\pytest.exe -q                   -> 93 passed, 25 guarded skips
```

Hosted CI runs the deterministic clarification through `/api/eval/token`,
browser signup and streamed `/api/chat/turns`, validates MCP/agent evidence,
inspects persisted PostgreSQL state read-only, and then executes the complete
calibration matrix. CI asserts all eight expected PASS/FAIL outcomes, verifies
the deterministic provider identity, and uploads the JSON evidence artifact.

Hosted calibration run: pending the first CI run for this commit.

## Remaining limitations

- Deterministic calibration proves evaluator correctness and transport wiring;
  it is not live Groq/GPT quality evidence and remains separate from P6-B.
- Public MCP Inspector qualification, cross-user MCP qualification and the
  deferred release gates remain outstanding.
- The suite never targets Supabase and reports missing required evidence as a
  failure rather than inferring success from health checks or search results.

