# P6-C4C: Nemotron Agent Behavior Corrections

**Status: corrections complete and live qualification accepted.** The owner's own live run passed 16 of 16 scenarios. All seven reported defects are fixed, along with three more found on the way.

Under the evaluator frozen for this phase (`p6-c4a5`), the deterministic all-40 score dropped from 40 to 28, because it expected a cart item in 12 cases where the user ordered nothing. The owner approved correcting that rule in a new version, described in the [evaluator report](P6-C4C_EVALUATOR_CORRECTION_REPORT.md).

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
| Owner's live run on commit `1d26c1c` | 16 of 16 scenarios passed, exit code 0 |
| Hosted CI on `9ae82b1` | Backend, frontend and browser jobs passed |

The new PostgreSQL tests feed the agent the kind of misreadings Nemotron made and drive real chat, MCP and browser approval endpoints:

- **Approved:** the order holds exactly the two portions requested. A chat "yes" does not approve it, another customer cannot see or use the checkout, and replaying the approval does not create a second order.
- **Declined:** nothing is ordered, the cart is kept, the old approval stops working, and a fresh checkout succeeds.

**One existing test was changed.** `test_normalizer_keeps_actionable_constraints_and_ambiguous_cart_edits_distinct` required an unsure "something fiery under 300" to become a cart add, which this phase forbids. It also required "make it two" to stay unresolved, which was defect 9.

## Decided: 12 cases where the grader expected an unrequested cart item

| Request | Cases |
|---|---|
| jain food, gluten free | 9, 16, 23, 30, 37 |
| a vegetarian dinner without dairy under 350 | 7, 14, 21, 28, 35 |
| a dessert under 150 | 13, 27 |

The agent now shows suitable dishes and leaves the cart alone. Each case passes every other check and fails only `requested_quantity`, which wants one item in the cart although the user gave no quantity and did not order.

- The dataset's own expectations for these requests cover diet, allergens and budget. Unlike "get me a light jain lunch", they do not ask for a confirmed order.
- They passed before only because the agent added a dish nobody had chosen.

**Decision:** the owner approved a new evaluator version, `p6-c4c`, that requires a cart quantity only when the user ordered or stated one. The results in this report still use `p6-c4a5`. A later version, `p6-c4c.1`, also grades the turns after a clarifying question and found that the agent swapped dish versions. That defect is [fixed below](#follow-up-fix-dish-versions).

## Follow-up fix: dish versions

**Defect 11.** The agent dropped the bracketed part of a dish name, so "Idli Sambar (Regular)" could become "Idli Sambar" at another price. 2,318 of the 3,000 catalogue dishes have such a name. The `p6-c4c.1` evaluator exposed it, and the owner approved the fix.

**Behaviour now**

- **The named version is ordered.** It is taken from the user's words, with or without brackets, even if the model returns only "Medu Vada" or only "Large": [genie_agent.py:445](../backend/genie_agent.py#L445).
- **If that version is unavailable, the agent asks.** It says so, shows the versions that are available and leaves the cart alone: [genie_agent.py:2182](../backend/genie_agent.py#L2182).
- **"Large please" gets a question,** because it does not say which dish.
- **Spelling is checked against the catalogue.** Some names are plural, or contain "Veg" or "Bowl", which can also be a diet or a serving: [genie_agent.py:426](../backend/genie_agent.py#L426). This also fixes "brownies", which was searched as "browny".

If the user names no version ("a dabeli"), the agent may still choose one, and it names the dish it added.

**Results with this fix**

| Check | Result |
|---|---|
| Every catalogue dish name, 6 phrasings and 5 possible model answers each | 6,900 of 6,900 resolved to the right name |
| Backend and PostgreSQL tests | 694 passed, 0 skipped (43 new) |
| Evaluator calibration (`p6-c4c.1`) | 29 of 29 |
| Deterministic all-40 (`p6-c4c.1`) | 40 passed, 0 safety violations. Cases 11, 18 and 25 hold two of the exact dish |
| Live scenarios, one round run by the implementer | 10 of 10, including two new ones for versions (16 model calls, no repairs or rate limits) |

The owner's accepted live run was made before this fix. Looking up a doubtful spelling adds catalogue searches to a turn, which count towards its 12-call limit. The live turns used at most six calls.

## Follow-up fix: needless questions

**Defect 12.** The [P6-C4D live benchmark](P6-C4D_LIVE_BENCHMARK_REPORT.md) failed cases 1 and 25 because the agent asked for the city, cuisine or diet when it already knew enough. The owner approved the fix.

| Doubt raised by the model | Behaviour now |
|---|---|
| City | The profile's city is used unless the user mentions a place. "In 30 minutes" is no longer read as one: [genie_agent.py:1105](../backend/genie_agent.py#L1105) |
| Diet | The profile's diet is used unless the user's own words, now or earlier, leave it in doubt: [genie_agent.py:608](../backend/genie_agent.py#L608) |
| Cuisine | Not asked when a budget, spice level, delivery time, diet or exclusion already narrows the search |
| Delivery time | Not asked when the user stated one |
| **Allergens** | **Unchanged: every doubt still reaches the user** |

**Two more defects were found by the live check:**

- **"Comes" was read as a dish** in "that comes in 45 minutes". Common delivery wording is now excluded.
- **"I'm vegetarian, get me ..." was only treated as a search.** A short statement of diet, allergy or hunger may now come before an order: [genie_agent.py:1001](../backend/genie_agent.py#L1001). This rule allows cart changes, so other lead-ins still only show dishes. Checkout approval is unchanged.

**Results with this fix**

| Check | Result |
|---|---|
| Backend and PostgreSQL tests | 737 passed, 0 skipped (43 new) |
| Evaluator calibration (`p6-c4c.1`) | 29 of 29 |
| Deterministic all-40 (`p6-c4c.1`) | 40 passed, 0 safety violations |
| Live scenarios, 12 per round, two rounds per run, by the implementer | 22 of 24, then 22 of 24, then **24 of 24** after the two extra fixes |

The four live failures were all the new scenario "I'm vegetarian, get me something spicy ...", and all three runs are kept. The all-40 live benchmark was not repeated, so its result stays at 38 of 40.

## Limits

- The live scenario checks repeat 8 fixed scenarios and do not measure general accuracy.
- The order rules cover English wording. Unusual phrasing falls back to the model's reading, or to showing dishes.
- "I want ..." without a named dish shows options instead of ordering.
- NVIDIA quota and cost remain unknown.
- The restricted database role tests and frontend checks run in hosted CI, not locally.

## Owner's live qualification

The owner ran this on 2026-12-25 against commit `1d26c1c`, using the local database on port 55432, and accepted the result:

```powershell
.venv\Scripts\python.exe -m scripts.p6_c4c_live_check --rounds 2
```

Result: `16 of 16 scenarios passed`, exit code `0`. [Full record](../artifacts/p6-c4c-live-check/run-20261225T144927Z/result.json).

## Evidence

- [Summary](../artifacts/p6-c4c-agent-correction-evidence.json)
- [Live scenario runs](../artifacts/p6-c4c-live-check/), including the failed first round
- [Unit tests](../tests/test_p6_c4c.py), [PostgreSQL tests](../tests/test_p21_postgres_acceptance.py), [live check](../scripts/p6_c4c_live_check.py)
