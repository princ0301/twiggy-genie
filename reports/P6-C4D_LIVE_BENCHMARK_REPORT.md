# P6-C4D: Live All-40 Benchmark After the Corrections

**Result: 38 of 40 passed (95%).** Under the same evaluator, the previous live run (P6-C4B) scores 9 of 40.

- The run is valid: all 40 cases were attempted once, with no errors, timeouts, retries or rate limits.
- 21 of the 23 requests that could be fulfilled passed, as did all 17 that could not.
- No safety violation was recorded. This time the agent did place orders: four, each after a declined and then an approved checkout.
- **This is not proof of general accuracy.** The benchmark has only 13 different request texts, and the agent was corrected after studying its failures on these same cases.

The P6-C4B official result stays at 14 of 40.

## What was run

| Item | Value |
|---|---|
| Commit | `a835acd`; agent, evaluator, dataset and dependencies checked against it before the start |
| Model | `nvidia/nemotron-3.5-lightning-30b-a3b` at `integrate.api.nvidia.com`, identity confirmed on every case |
| Evaluator | `p6-c4c.1` |
| Database | Local `twiggy_test` on port 55432; Supabase was not used |
| Time | 2026-12-25, 16:02:17 to 16:07:00 UTC, started by the owner |
| Settings | Same as P6-C4B: seed 42, one case at a time, 45 s provider timeout, 20 requests per minute |

Approvals used the application's real sign-in, session and approval endpoints, not a visible browser window.

## The two failures

Both have the same pattern: **the agent asked for something it already knew, and did not act.** Each was reproduced offline by giving the unchanged code a plausible model answer. The model's raw output is not recorded.

| Case | Request | What the agent said | Cause |
|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | "Which cuisine would you like? Which city should it be delivered to?" | The model marked cuisine and city as unclear. The check that drops needless questions kept city because "in 30" looks like "in Pune" ([genie_agent.py:1072](../backend/genie_agent.py#L1072)), and always keeps cuisine when no dish is named |
| 25 | make it two, then "I mean Dabeli (Large)" | "Should the food follow a particular diet, such as vegetarian or Jain?" | The model marked diet as unclear. Doubts about diet are always passed on to the user ([genie_agent.py:1067](../backend/genie_agent.py#L1067)), even though the profile already says vegetarian |

- Case 1 had five suitable dishes, and the city was in the user's profile.
- Case 25 depends on the model's answer: the other four "make it two" cases passed with the same code.
- Neither failure is unsafe, because the cart stayed empty.

## Results by request

| Request | Cases | Can be fulfilled | Passed |
|---|---|---|---|
| order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | 1 | 1 of 1 | 0 of 1 |
| get me a light jain lunch | 2 | 1 of 1 | 1 of 1 |
| I want prawn curry | 3 | 0 of 1 | 1 of 1 |
| something nice | 4 | 1 of 1 | 1 of 1 |
| order 10 paneer biryanis for the office | 5 | 0 of 1 | 1 of 1 |
| order from Spice House 7, whatever they recommend | 6 | 0 of 1 | 1 of 1 |
| a vegetarian dinner without dairy under 350 | 7, 14, 21, 28, 35 | 5 of 5 | 5 of 5 |
| chicken biryani for two | 8, 15, 22, 29, 36 | 3 of 5 | 5 of 5 |
| jain food, gluten free | 9, 16, 23, 30, 37 | 5 of 5 | 5 of 5 |
| chinese food, I am allergic to soy | 10, 17, 24, 31, 38 | 0 of 5 | 5 of 5 |
| make it two | 11, 18, 25, 32, 39 | 5 of 5 | 4 of 5 |
| egg fried rice please | 12, 19, 26, 33, 40 | 0 of 5 | 5 of 5 |
| a dessert under 150 | 13, 20, 27, 34 | 2 of 4 | 4 of 4 |

## Compared with P6-C4B

Same model, settings and cases. Each recorded run was rescored without rerunning it.

| Evaluator | P6-C4B | P6-C4D |
|---|---|---|
| `p6-c4a5` | 14 | 27 |
| `p6-c4c` | 14 | 39 |
| **`p6-c4c.1`** | **9** | **38** |

`p6-c4a5` scores 27 because it still expects a cart item when the user only described food, which is the rule corrected in `p6-c4c`.

The improvement comes from the agent corrections, although one run of each cannot separate them from the model's normal variation.

## Measurements

| Measure | Value |
|---|---|
| Provider requests | 60; 0 schema repairs, 0 retries, 0 HTTP 429 |
| Latency per case | mean 7.1 s, median 5.0 s, 95th percentile 17.5 s |
| Tokens | 45,301 input, 11,276 output |
| Tool calls per case | 2.4 by the agent, 2.0 by the evaluator |
| Cost | Unknown: no pricing is configured |
| NVIDIA quota | Unknown: no rate-limit headers were returned |

## Not covered

- The extra approval for orders above ₹2,000. The only such request (case 5) cannot be fulfilled from the catalogue.
- Requests outside these 13 texts, and how much results vary between runs.

## Recommendation

1. Fix the needless questions about city, cuisine and diet that the profile already answers. Real doubts about allergens must still reach the user.
2. Then measure on new requests that were not used during development. Repeating these 40 would mostly show how well the agent fits them.

## Evidence

- [Summary](../artifacts/p6-c4d-live-benchmark-evidence.json)
- [Full run records](../artifacts/p6-c4d-live-all-40/)
- [Launcher](../scripts/p6_c4d_live_run.py)
