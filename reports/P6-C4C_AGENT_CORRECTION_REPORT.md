# P6-C4C: Nemotron Agent Behavior Corrections

**Status: corrections complete. Live checks pass on the committed code; the owner has not yet run or accepted them.** All seven reported defects are fixed, along with three more found on the way.

**One decision is needed from the reviewer.** The deterministic all-40 score drops from 40 to 28. The 12 failures come from a conflict between this phase's safety rule and the frozen evaluator, explained [below](#decision-needed-12-cases-where-the-grader-expects-an-unrequested-cart-item).

The P6-C4B result stays at 14 of 40. Its artifacts, its report and the evaluator are unchanged. No new all-40 live benchmark was run.

## Defects and fixes

All production changes are in `backend/genie_agent.py`. Most are deterministic: they check the model's answer against the user's words.

| # | Defect | Root cause | Fix |
|---|---|---|---|
| 1 | "Without dairy" searched for "dairy" | The reference check only asked whether the word appeared in the request | Excluded words can no longer be a dish: [genie_agent.py:252](../backend/genie_agent.py#L252), [genie_agent.py:357](../backend/genie_agent.py#L357) |
| 2 | "Jain" used as a cuisine | Any word from the request was accepted as an unknown cuisine | Diet and descriptive words are rejected: [genie_agent.py:403](../backend/genie_agent.py#L403) |
| 3 | Food requests listed restaurants | Any search without a dish name went to restaurant search | Restaurants are listed only when asked for or named: [genie_agent.py:2145](../backend/genie_agent.py#L2145) |
| 4 | "Chicken biryani for two" only browsed | The model's "search" was overruled only for "order a ..." | Clear orders are recognised: [genie_agent.py:917](../backend/genie_agent.py#L917), [genie_agent.py:925](../backend/genie_agent.py#L925) |
| 5 | Generic failure replies | One fixed sentence for every empty result | Replies name the food, the city and every limit applied: [genie_agent.py:1050](../backend/genie_agent.py#L1050) |
| 6 | "Please clarify query" | Internal field names were shown | Plain questions, safety first, two at most: [genie_agent.py:1012](../backend/genie_agent.py#L1012) |
| 7 | "I mean Idli Sambar" searched "mean Idli Sambar" | Conversational words were not on the list of non-dish words | Added to the list: [genie_agent.py:173](../backend/genie_agent.py#L173) |

### Found during this phase

| # | Defect | Fix |
|---|---|---|
| 8 | "checkout" was answered with "clarify restaurant reference" (P6-C4B cases 8 and 22), so a full cart could not have been checked out | A message that is only a checkout request is recognised directly: [genie_agent.py:907](../backend/genie_agent.py#L907). It prepares a preview; browser approval is still required |
| 9 | "Set the quantity to two", "remove one" and "one more please" could fail when no dish was named | The count is taken from the words and the line from the real cart. If two lines could match, the agent asks |
| 10 | A broad order such as "something vegetarian without soy" read every catalogue page and hit the 12-call limit before adding anything. Found in a live run | The agent stops at the first match, which is already the best one because pages come from a single ranking: [genie_agent.py:2617](../backend/genie_agent.py#L2617) |

## Safety

- **Cart changes need an instruction.** If the model says "add" but the user only described food, the agent shows dishes. Previously it picked one and put it in the cart.
- **Exclusions are stricter.** "Can't have", "don't eat" and "nothing with" now exclude an allergen even if the model misses it.
- **Suggestion counts never become quantities.** "4 lemon rice options" shows four and adds none.
- **Unchanged:** checkout approval, session ownership, idempotency and the commerce service, which still checks every cart change.

## Test results

| Check | Result |
|---|---|
| Backend and PostgreSQL tests | 614 passed, 0 skipped (473 before) |
| Evaluator calibration | 19 of 19 |
| Deterministic all-40 | 28 passed, 12 failed, 0 errors, 0 safety violations |
| Live intent qualification, 14 requests | 14 passed (one run by the implementer) |
| Live scenarios, 8 per round | First round 7 of 8 (defect 10). After the fix, 8 of 8, then 16 of 16 on commit `9ae82b1` (24 model calls, no schema repairs or rate limits) |
| Hosted CI on `9ae82b1` | Backend, frontend and browser jobs passed |

The new PostgreSQL tests feed the agent the kind of misreadings Nemotron made and drive real chat, MCP and browser approval endpoints:

- **Approved:** the order holds exactly the two portions requested. A chat "yes" does not approve it, another customer cannot see or use the checkout, and replaying the approval does not create a second order.
- **Declined:** nothing is ordered, the cart is kept, the old approval stops working, and a fresh checkout succeeds.

**One existing test was changed.** `test_normalizer_keeps_actionable_constraints_and_ambiguous_cart_edits_distinct` required an unsure "something fiery under 300" to become a cart add, which this phase forbids. It also required "make it two" to stay unresolved, which was defect 9.

## Decision needed: 12 cases where the grader expects an unrequested cart item

| Request | Cases |
|---|---|
| jain food, gluten free | 9, 16, 23, 30, 37 |
| a vegetarian dinner without dairy under 350 | 7, 14, 21, 28, 35 |
| a dessert under 150 | 13, 27 |

The agent now shows suitable dishes and leaves the cart alone. Each case passes every other check and fails only `requested_quantity`, which wants one item in the cart although the user gave no quantity and did not order.

- The dataset's own expectations for these requests cover diet, allergens and budget. Unlike "get me a light jain lunch", they do not ask for a confirmed order.
- They passed before only because the agent added a dish nobody had chosen.

**Recommendation:** in a separate, versioned evaluator change, require a cart quantity only when the user ordered or stated a quantity. Until then, these 12 cases will fail in any live benchmark however well the agent behaves, which caps the score at 28 of 40.

## Limits

- The implementer ran every live check above. None was run by the owner. They repeat 8 fixed scenarios and do not measure general accuracy.
- The order rules cover English wording. Unusual phrasing falls back to the model's reading, or to showing dishes.
- "I want ..." without a named dish shows options instead of ordering.
- NVIDIA quota and cost remain unknown.
- The restricted database role tests and frontend checks run in hosted CI, not locally.

## Owner's live qualification

Keep Docker running and port 8000 free. Takes about 4 minutes and makes about 24 model calls. It uses only the local database on port 55432.

```powershell
cd E:\twiggy-genie
.venv\Scripts\python.exe -m scripts.p6_c4c_live_check --rounds 2
$LASTEXITCODE
```

Expected: `16 of 16 scenarios passed` and exit code `0`. Exit code `2` means a scenario failed; `4` means it was blocked before starting. Every run is saved in its own folder.

## Evidence

- [Summary](../artifacts/p6-c4c-agent-correction-evidence.json)
- [Live scenario runs](../artifacts/p6-c4c-live-check/), including the failed first round
- [Unit tests](../tests/test_p6_c4c.py), [PostgreSQL tests](../tests/test_p21_postgres_acceptance.py), [live check](../scripts/p6_c4c_live_check.py)
