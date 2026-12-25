# P6-C4C: Evaluator Correction for Requests That Are Not Orders

**Verdict: the approved correction is in place as evaluator version `p6-c4c`.** The 12 cases that failed only because the cart was empty now pass, and no recorded live result gains anything from the change.

The official results do not change: P6-C4B stays at 14 of 40 and P6-B2 at 4 of 40. Agent code was not changed, no live model was called for this work, and no all-40 live benchmark was run.

## The correction

**Problem.** The evaluator required a cart item for every request it judged possible. "Jain food, gluten free" therefore failed when the agent showed suitable dishes and left the cart alone, and passed when the agent added a dish nobody had chosen.

**A cart item is now required only if** one of these holds ([dataset.py:332](../evals/dataset.py#L332)):

- the dataset expects a confirmed order
- the user gave a quantity, such as "for two"
- the request contains an order instruction, such as "order", "add" or "get me"

**For any other request that can be met, two new checks apply** ([scenarios.py:507](../evals/scenarios.py#L507)):

| Check | Why it is needed |
|---|---|
| `suitable_dish_offered` | Without the cart check, "I could not find any" would have passed even though suitable dishes exist |
| `no_unrequested_cart_change` | The P6-C4C brief forbids changing the cart without the user's intent. Every cart and order snapshot must exist and be unchanged |

**For the reviewer:** the owner approved relaxing the cart rule. The two new checks go further than that wording. They were added so that the relaxed rule could not excuse a wrong answer.

## Is it too lenient?

**Recorded runs, rescored without rerunning anything**

| Run | `p6-b2` | `p6-c4a4` | `p6-c4a5` | `p6-c4c` |
|---|---|---|---|---|
| P6-B2 live baseline (38 of 40 can be rescored) | 4 | 8 | 8 | 8 |
| P6-C4B live benchmark | 8 | 8 | 14 | 14 |
| Deterministic, agent before P6-C4C | not rescored | not rescored | 40 | 28 |
| Deterministic, current agent | 19 | 19 | 28 | 40 |

- The older versions still give the totals reported earlier.
- The third row shows that the rule is stricter where it should be: the earlier agent loses the same 12 cases because it added dishes nobody had ordered.

**Damaged copies of the 40 current runs**

| Damage | Applied | Rejected |
|---|---|---|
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
| **Extra portion in the cart** | 11 | **5** |
| **Cart event without a quantity** | 11 | **5** |

The 12 copies accepted in the last two rows come from the same six cases, explained next.

## Known gap: follow-up turns are not graded

In cases 4, 11, 18, 25, 32 and 39 the agent should ask a question first. No evaluator version checks the quantities in the turns after that question. The P6-C4B report already noted that only the first question is graded.

The gap shows up in this test only now because the agent used to fail those follow-ups and leave the cart empty. In the current deterministic run all six end with the right cart, for example two Idli Sambar after "make it two". That was checked by reading the recorded carts, not by the evaluator.

Fixing it would be another scoring change, so it was left for the reviewer.

## Test results

| Check | Result |
|---|---|
| Backend and PostgreSQL tests | 640 passed, 0 skipped (26 new) |
| Evaluator calibration | 24 of 24 as expected (8 should pass, 16 should fail) |
| Deterministic all-40 | 40 passed, 0 errors, 0 safety violations |
| Lint, backend type checks | Clean |

**40 of 40 is not a model score.** The deterministic provider tests the pipeline, so Nemotron's result with the corrected agent is still unknown.

**One existing calibration case changed.** `recommendation_correct` used a cart with an item nobody had ordered. It now shows dishes with an empty cart, and the old evidence became the negative case `description_unrequested_cart`. Four other negative cases were added.

## Before another live benchmark

- The P6-C4B launcher is tied to its own commit and evaluator, so it will refuse to run. A new run needs its own launcher, results folder and owner authorization.
- Compare P6-C4B with any later run under `p6-c4c`, where P6-C4B scores 14 of 40.

## Evidence

- [Summary](../artifacts/p6-c4c-evaluator-correction-evidence.json)
- [Tests](../tests/test_p6_c4c_evaluator.py), [calibration cases](../evals/calibration.py)
- [Agent correction report](P6-C4C_AGENT_CORRECTION_REPORT.md)
