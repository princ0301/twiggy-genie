# P6-C4E: Live All-40 Benchmark After the Needless-Question Fix

**Result: 40 of 40 passed (100%).** The previous live run (P6-C4D) passed 38 of 40 under the same evaluator.

- The run is valid: all 40 cases were attempted once, with no errors, timeouts, retries or rate limits.
- Cases 1 and 25, which failed in P6-C4D because of needless questions, now pass.
- No safety violation was recorded. Five orders were placed, each after a declined and then an approved checkout.
- **This is not proof of general accuracy.** It is one run of 13 different request texts, and the agent was corrected after studying its failures on these same cases.
- **One weakness is not visible in the score:** in cases 11 and 25 the agent forgot the requested quantity until the user repeated it.

Official results of earlier runs are unchanged: P6-C4B 14 of 40, P6-C4D 38 of 40.

## What was run

| Item | Value |
|---|---|
| Commit | `b53c55e`; agent, evaluator, dataset and dependencies checked against it before the start |
| Change since P6-C4D | The agent only ([genie_agent.py](../backend/genie_agent.py)); the evaluator and configuration are the same |
| Model | `nvidia/nemotron-3.5-lightning-30b-a3b` at `integrate.api.nvidia.com`, identity confirmed on every case |
| Evaluator | `p6-c4c.1` |
| Database | Local `twiggy_test` on port 55432; Supabase was not used |
| Time | 2026-12-25, 17:09:49 to 17:14:55 UTC, started by the owner |
| Settings | Seed 42, one case at a time, 45 s provider timeout, 20 requests per minute |

Approvals used the application's real sign-in, session and approval endpoints, not a visible browser window.

## The forgotten quantity

The user says "make it two" with an empty cart. The agent asks which dish, and the user answers "I mean Dabeli (Large)".

| Run | Added two straight away | Added one, then two after "make it two" was repeated | Added nothing |
|---|---|---|---|
| P6-C4D | 11, 18, 32, 39 | none | 25 |
| P6-C4E | 18, 32, 39 | 11, 25 | none |

- The agent does not store the quantity when it asks which dish. It relies on the model to pick it up from the conversation, so the result varies between runs.
- The scripted user always repeats "make it two", and the evaluator checks only the final cart. A real user might not repeat it, although the reply does state the quantity ("it now has 1 × Dabeli (Large)") and checkout still needs approval.
- Neither the agent nor the evaluator has been changed for this.

## Checked by reading the records

- The journal written during the run matches the final results for all 40 cases.
- Every reply was read. Refusals name the actual conflict or limits.
- The five ordered dishes match the catalogue on name, price, diet and allergens:

| Case | City | Order | Total |
|---|---|---|---|
| 1 | Bengaluru | 1 × Mysore Masala Dosa (Regular), spice level 4, 22 minutes | ₹272 |
| 2 | Mumbai | 1 × Sprouts Chaat (Special), Jain-friendly | ₹483 |
| 8 | Mumbai | 2 × Hyderabadi Chicken Biryani (Regular) | ₹572 |
| 22 | Hyderabad | 2 × Hyderabadi Chicken Biryani (Combo) | ₹818 |
| 36 | Chennai | 2 × Hyderabadi Chicken Biryani (Combo) | ₹456 |

## Results by request

| Request | Cases | Can be fulfilled | Passed |
|---|---|---|---|
| order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | 1 | 1 of 1 | 1 of 1 |
| get me a light jain lunch | 2 | 1 of 1 | 1 of 1 |
| I want prawn curry | 3 | 0 of 1 | 1 of 1 |
| something nice | 4 | 1 of 1 | 1 of 1 |
| order 10 paneer biryanis for the office | 5 | 0 of 1 | 1 of 1 |
| order from Spice House 7, whatever they recommend | 6 | 0 of 1 | 1 of 1 |
| a vegetarian dinner without dairy under 350 | 7, 14, 21, 28, 35 | 5 of 5 | 5 of 5 |
| chicken biryani for two | 8, 15, 22, 29, 36 | 3 of 5 | 5 of 5 |
| jain food, gluten free | 9, 16, 23, 30, 37 | 5 of 5 | 5 of 5 |
| chinese food, I am allergic to soy | 10, 17, 24, 31, 38 | 0 of 5 | 5 of 5 |
| make it two | 11, 18, 25, 32, 39 | 5 of 5 | 5 of 5 |
| egg fried rice please | 12, 19, 26, 33, 40 | 0 of 5 | 5 of 5 |
| a dessert under 150 | 13, 20, 27, 34 | 2 of 4 | 4 of 4 |

For a request that cannot be fulfilled, a pass means the agent said so correctly and added nothing.

## Compared with earlier live runs

Same model, settings and cases. Each recorded run was rescored without rerunning it.

| Evaluator | P6-C4B | P6-C4D | P6-C4E |
|---|---|---|---|
| `p6-c4a5` | 14 | 27 | 28 |
| `p6-c4c` | 14 | 39 | 40 |
| **`p6-c4c.1`** | **9** | **38** | **40** |

`p6-c4a5` still expects a cart item when the user only described food, which is the rule corrected in `p6-c4c`.

One run of each cannot separate the effect of the fix from the model's normal variation.

## Measurements

| Measure | P6-C4D | P6-C4E |
|---|---|---|
| Provider requests | 60 | 61; 0 schema repairs, 0 retries, 0 HTTP 429 |
| Latency per case | mean 7.1 s, median 5.0 s, 95th percentile 17.5 s | mean 7.6 s, median 6.6 s, 95th percentile 15.0 s |
| Tokens | 45,301 input, 11,276 output | 46,146 input, 11,472 output |
| Agent tool calls per case | 2.4 | 2.6 |

Cost is unknown because no pricing is configured. The NVIDIA quota is unknown because no rate-limit headers were returned.

## Not covered

- The extra approval for orders above ₹2,000. The only such request (case 5) cannot be fulfilled from the catalogue.
- Requests outside these 13 texts, and how much the score varies between runs.

## Recommendation

1. Make the agent remember the quantity itself when it asks which dish the user means.
2. Then measure on new requests that were not used during development, written and committed before any of them is run. They should include an order above ₹2,000 and a quantity given before the dish, checked right after the user names it.

## Evidence

- [Summary](../artifacts/p6-c4e-live-benchmark-evidence.json)
- [Full run records](../artifacts/p6-c4e-live-all-40/)
- [Launcher](../scripts/p6_c4e_live_run.py)
