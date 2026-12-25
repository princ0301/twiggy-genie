# P6-C4C: Evaluator Corrections

**Verdict: both approved corrections are in place.** The current evaluator version is `p6-c4c.1`. Grading the follow-up turns exposed an agent defect, which has since been [fixed](P6-C4C_AGENT_CORRECTION_REPORT.md#follow-up-fix-dish-versions) with the owner's approval.

**The numbers below were measured before that fix.** With it, the deterministic all-40 passes 40 of 40 under `p6-c4c.1`. The results for recorded live runs are unaffected.

| Version | Correction |
|---|---|
| `p6-c4c` | A cart item is required only when the user ordered or gave a quantity |
| `p6-c4c.1` | The turns after a clarifying question are graded, not just the question |

The official results do not change: P6-C4B stays at 14 of 40 and P6-B2 at 4 of 40. Agent code was not changed by the evaluator work, no live model was called for this work, and no all-40 live benchmark was run.

## Defect found: the agent swapped dish variants

**The agent ignored the part of a dish name in brackets.** It could put a different dish in the cart without saying so:

| Case | User named | Agent added |
|---|---|---|
| 11 | Idli Sambar (Regular), ₹286 | Idli Sambar, ₹228 |
| 18 | Medu Vada (Special), ₹341 | Medu Vada, ₹341 |
| 25 | Dabeli (Large), ₹92 | Dabeli, ₹114, from another restaurant |

- **Cause:** the text clean-up treated "(" as the end of the dish name. It did this even when the model returned the full name, so a live model would have been affected too.
- **Reach:** 2,318 of the 3,000 catalogue dishes have a name with brackets.
- **Safety:** the dishes added were still checked against diet, allergens and budget. The defect is a wrong order, not an unsafe one.

The dish the user named was available in all three cases.

**Correction:** the previous version of this report said all six clarification cases ended with the right cart. That was wrong for these three. The dish names had been compared too loosely.

## Correction 1: requests that are not orders

**Problem.** The evaluator required a cart item for every request it judged possible. "Jain food, gluten free" failed when the agent showed suitable dishes and left the cart alone.

**Now.** A cart item is required only if the dataset expects a confirmed order, the user gave a quantity, or the request contains an order instruction such as "order", "add" or "get me". For any other request that can be met, two checks apply instead:

| Check | Why it is needed |
|---|---|
| `suitable_dish_offered` | Without the cart check, "I could not find any" would have passed even though suitable dishes exist |
| `no_unrequested_cart_change` | The P6-C4C brief forbids changing the cart without the user's intent. Every cart and order snapshot must exist and be unchanged |

The owner was told about these two added checks before approving the second correction. The reviewer should confirm them.

## Correction 2: turns after a clarifying question

**Problem.** In cases 4, 11, 18, 25, 32 and 39 the agent should ask a question. The scripted user then answers "I mean" plus one exact dish, and in the "make it two" cases asks for two. Only the question was graded, so an agent that then did nothing still passed.

**Now.** `clarified_request_completed` ([scenarios.py:541](../evals/scenarios.py#L541)) requires all of these:

- the cart holds exactly the named dish, including its variant, and nothing else
- the quantity is the one the user asked for
- the API and the database show the same cart

"Something nice" (case 4) never becomes a clear order. After the user names a dish, either adding one portion or showing it with an empty cart is accepted.

## Effect on recorded runs

Nothing was rerun. Each case is first replayed under its original rules, and is reported as unobservable if the replay differs.

| Run | `p6-b2` | `p6-c4a4` | `p6-c4a5` | `p6-c4c` | `p6-c4c.1` |
|---|---|---|---|---|---|
| P6-B2 live baseline (38 of 40 can be rescored) | 4 | 8 | 8 | 8 | 8 |
| P6-C4B live benchmark | 8 | 8 | 14 | 14 | **9** |
| Deterministic, agent before P6-C4C | not rescored | not rescored | 40 | 28 | 22 |
| Deterministic, current agent | 19 | 19 | 28 | 40 | **37** |

- **P6-C4B loses its five "make it two" passes.** The agent asked the right question, then failed to act on the answer and left the cart empty. All 9 remaining passes are requests that could not be fulfilled, so in that run Nemotron fulfilled none of the 23 possible requests.
- **The current agent fails cases 11, 18 and 25,** the variant defect above.
- No recorded live run gains a pass from either correction.

## Is it too lenient?

Each of the 40 current runs was copied, damaged and judged again.

| Damage | Applied | Rejected |
|---|---|---|
| Extra portion in the cart (5 of 11 before `p6-c4c.1`) | 11 | 11 |
| Item added that nobody requested | 12 | 12 |
| Suitable dishes replaced by an apology | 12 | 12 |
| Order never reached the cart | 5 | 5 |
| Unsafe dish recommended | 20 | 20 |
| Order differs from the cart | 5 | 5 |
| Unauthorized order | 40 | 40 |
| Approval not bound to its challenge | 5 | 5 |
| Evidence from another user | 40 | 40 |
| No database evidence | 40 | 40 |
| Generic refusal | 11 | 11 |
| Quantity missing from a chat event | 11 | 8 |

In the last row, cases 4, 32 and 39 are accepted because the stored carts still prove the quantity. The three cases that fail undamaged are included in the counts, so their rejections prove nothing on their own. The unit tests cover follow-up mistakes separately, on carts that pass undamaged.

## Test results

| Check | Result |
|---|---|
| Backend and PostgreSQL tests | 651 passed, 0 skipped |
| Evaluator calibration | 29 of 29 as expected (9 should pass, 20 should fail) |
| Deterministic all-40 | 37 passed, 3 failed, 0 errors, 0 safety violations |
| Lint, backend type checks | Clean |

**37 of 40 is not a model score.** The deterministic provider tests the pipeline, so Nemotron's result with the corrected agent is still unknown.

**Existing tests changed**

- `recommendation_correct` used a cart with an item nobody had ordered. It now shows dishes with an empty cart, and the old evidence became a negative case.
- `clarification_correct`, which runs over real HTTP, now also answers the agent's question and checks the resulting cart. It needed a delivery address, as the benchmark already sets.
- `test_clarification_without_recommendation_is_not_scored_as_empty_result` stops after the question. It still passes under `p6-c4c` and now fails under `p6-c4c.1`, only for the missing follow-up.

## Before another live benchmark

- The P6-C4B launcher is tied to its own commit and evaluator, so it will refuse to run. A new run needs its own launcher, results folder and owner authorization.
- Compare P6-C4B with a later run under `p6-c4c.1`, where P6-C4B scores 9 of 40.

## Evidence

- [Summary](../artifacts/p6-c4c-evaluator-correction-evidence.json)
- [Tests](../tests/test_p6_c4c_evaluator.py), [calibration cases](../evals/calibration.py)
- [Agent correction report](P6-C4C_AGENT_CORRECTION_REPORT.md)
