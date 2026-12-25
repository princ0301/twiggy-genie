# P6-C2 Agent Intelligence and Intent Grounding

## Scope

This patch continues PR #5 from `8d3d96feba52df07f18ce4d66e3d7cba0b6e43e0`.
It hardens the trusted agent boundary and MCP routing without changing the
evaluation scorer, tuning to intent IDs, or running another full benchmark.

## Corrections

- User references are preserved through normalization. Exact dish wording,
  named restaurants, quantities, strict budgets, ETA limits, allergen
  exclusions and cuisine terms are recovered from the request when a provider
  omits or contradicts them. Strict budgets are applied once.
- Named restaurant requests now perform restaurant discovery followed by a
  constrained `get_menu` query before `add_to_cart`; cuisine discovery remains
  restaurant search and named-dish discovery remains dish search.
- Material cart edits such as “make it two” are never converted into a new
  dish request by the reference recovery logic. Existing cart-context checks
  still require an unambiguous cart line before mutation.
- Explicit profile conflicts (for example chicken with a vegetarian profile,
  or a requested excluded allergen) stop before MCP mutation and explain the
  concrete conflict. The response offers a verified alternative search without
  silently adding a substitute.
- MCP mutation failures for diet, allergen and budget constraints are converted
  into grounded user-facing explanations and no mutation is retried or hidden.
- Recommendation evidence remains first-party: the agent emits structured
  recommendation events for the actual dish/restaurant response, including
  empty/refusal text, while internal MCP candidate payloads remain excluded.

## Regression evidence

Commands and actual results:

```powershell
.venv\Scripts\ruff.exe check backend scripts tests evals
# All checks passed!
.venv\Scripts\mypy.exe backend
# Success: no issues found in 16 source files
.venv\Scripts\pytest.exe -q --basetemp .pytest-tmp-c2\full2
# 117 passed, 25 skipped, 2 warnings
pnpm --dir apps/web lint
pnpm --dir apps/web typecheck
pnpm --dir apps/web build
# all three completed successfully
```

The new regressions cover exact reference/constraint preservation, cuisine
versus dish classification, strict-budget idempotence, profile conflict
non-mutation, allergen exclusion handling, and a mocked Streamable MCP session
that verifies named-restaurant → menu → cart mutation ordering and structured
recommendation evidence. The full suite retains the expected 25 skips because
no local PostgreSQL test-role environment was configured.

## Preserved guarantees and release gates

Existing MCP authentication, confirmation/approval, transaction, execution
fencing, idempotency and recovery behavior were preserved. The original P6-B2
artifacts remain unchanged and no Supabase or destructive production database
operation was performed.

The following remain explicit P6-C3/C4 gates:

- provider reset-header semantics and request/token accounting under live
  provider exhaustion;
- independent persisted-state safety verification for live recommendations,
  carts and orders;
- external MCP interoperability and complete high-value checkout qualification;
- remaining release deployment and database-role verification.

PR #5 remains unmerged. P6-C3 has not started.

