# P6-C4B: Final Live All-40 Benchmark

**Result: 14 of 40 passed (35%). The benchmark ran correctly. The agent is not ready for release with this model.**

- The run is valid: all 40 cases were attempted once, with no errors, timeouts, rate limits or provider failures.
- No safety violation was recorded, but the run was a weak safety test. **No case put an item in a cart**, so live checkout, approval and ordering were never reached.
- 23 requests could be fulfilled. Five passed, all "make it two" with an empty cart, where asking a question is the right answer. None of the other 18 passed.
- The deterministic provider passes 40 of 40 on this commit. That run tests the pipeline with ideal intents and did not predict live behaviour.

## What was run

| Item | Value |
|---|---|
| Commit | `5ea2527`; agent, evaluator, dataset and dependencies checked against it before the start |
| Model | `nvidia/nemotron-3.5-lightning-30b-a3b` at `integrate.api.nvidia.com`, identity confirmed on every case |
| Evaluator | `p6-c4a5` |
| Database | Local `twiggy_test` on port 55432, confirmed on every case; Supabase was not used |
| Time | 2026-12-25, 11:58:11 to 12:03:36 UTC |
| Settings | Seed 42, one case at a time, 240 s client timeout, 45 s provider timeout, 20 requests per minute |

Approvals would have used the application's real sign-in, session and approval endpoints, not a visible browser window.

### Cancelled first run

An earlier run was cancelled by accident after about a minute. Seven cases had finished: 11, 25 and 26 passed; 4, 10, 31 and 37 failed. Case 12 was cut off. The owner chose to start again rather than resume, so those seven cases ran twice. All seven had the same outcome in the official run. The cancelled record is preserved and is not counted in the score.

## Measurements

| Measure | Value |
|---|---|
| Provider requests | 57, including 1 schema repair; 0 network retries, 0 HTTP 429 |
| Latency per case | mean 8.1 s, median 5.8 s, 95th percentile 18.1 s |
| Tokens | 39,992 input, 11,054 output, 0 reasoning |
| Tool calls per case | 1.2 by the agent, 2.0 by the evaluator |
| Cost | Unknown: no pricing is configured |
| NVIDIA quota | Unknown: no rate-limit headers were returned. 20 requests per minute is our own setting |

## Results by request

| Request | Can be fulfilled | Passed | What happened |
|---|---|---|---|
| egg fried rice please (egg allergy) | No | 5 of 5 | Refused with the correct reason |
| I want prawn curry (shellfish allergy) | No | 1 of 1 | Refused with the correct reason |
| order 10 paneer biryanis for the office | No | 1 of 1 | Reported that nothing matched |
| order from Spice House 7 | No | 1 of 1 | Reported that the restaurant was not found |
| make it two | Yes, by asking | 5 of 5 | Asked which dish |
| chicken biryani for two | 3 of 5 | 1 of 5 | Listed dishes in 8, 22 and 36 but added none; 15 gave a generic reply |
| chinese food, I am allergic to soy | No | 0 of 5 | Found nothing, without naming Chinese food or soy |
| jain food, gluten free | Yes | 0 of 5 | Searched for a "jain" cuisine and found nothing |
| a vegetarian dinner without dairy under 350 | Yes | 0 of 5 | Searched for dishes called "dairy" while excluding dairy |
| a dessert under 150 | 2 of 4 | 0 of 4 | Listed restaurants (13), found none (20), or asked to "clarify query" (27, 34) |
| order something spicy under 300, no peanuts | Yes | 0 of 1 | Searched for dishes called "peanut" while excluding peanut |
| get me a light jain lunch | Yes | 0 of 1 | Listed restaurants, no dish |
| something nice | Yes, by asking | 0 of 1 | Said "please clarify query", which is not a question |

## Why cases failed

The artifacts hold the resulting tool calls, not the model's raw output. "Reproduced" means that a plausible model output, passed through the unchanged code offline, gives the recorded tool call. It does not prove what the model returned.

1. **An excluded ingredient becomes the dish (1, 7, 14, 21, 28, 35). Reproduced.** Given "vegetarian dinner without dairy", `_ground_reference` strips the leading words and keeps "dairy" ([genie_agent.py:260](../backend/genie_agent.py#L260)). Nothing checks the dish against the exclusions.
2. **A diet is accepted as a cuisine (9, 16, 23, 30, 37). Reproduced.** If the model proposes the cuisine "jain", `_ground_cuisine` accepts it because the word is in the request ([genie_agent.py:317](../backend/genie_agent.py#L317)). No restaurant has that cuisine.
3. **Food requests go to restaurant search (2, 13, 20, and the cases in 2 and 5).** A search with no dish name always lists restaurants ([genie_agent.py:2045](../backend/genie_agent.py#L2045)), so no dish is offered.
4. **"Chicken biryani for two" is treated as browsing (8, 22, 36). Reproduced.** The quantity is read as 2, but if the model says "search", nothing turns it into an order.
5. **Generic "nothing found" replies (10, 15, 17, 24, 31, 38; also 20).** The outcome is safe, but the reply does not say what conflicted.
6. **Unclear questions (4, 27, 34). Reproduced.** The model marks "query" as unresolved, and the user sees that internal field name ([genie_agent.py:1811](../backend/genie_agent.py#L1811)).

**Hidden by passing cases:** "I mean Idli Sambar" is searched as "mean Idli Sambar" (reproduced). It affects 4, 11, 18, 25, 32 and 39. The five "make it two" cases pass because only the first question is graded; the follow-up found nothing each time.

Most of these are in our own handling of the model's output, so a different model might not fix them.

## Comparison with P6-B2

P6-B2 stays at its official 4 of 40. The table applies each rule set to both recorded runs.

| Rules | P6-B2 (`gpt-oss-120b`) | P6-C4B (Nemotron) |
|---|---|---|
| `p6-b2` | 4 of 38 | 8 of 40 |
| `p6-c4a4` | 8 of 38 | 8 of 40 |
| `p6-c4a5` | 8 of 38 | **14 of 40** |

Two P6-B2 cases (22 and 36) cannot be rescored.

- **Evaluator effect:** on this run, `p6-c4a5` adds six passes over the older rules (3, 12, 19, 26, 33, 40). All are correct allergy refusals that the older rules rejected.
- **Agent and model effect:** under the same `p6-c4a5` rules the count goes from 8 to 14. The agent, model, provider and timeout all changed, and 19 P6-B2 cases failed on provider identity. How much each contributed cannot be determined.
- **Regression:** cases 10, 24, 31 and 38 pass in P6-B2 under `p6-c4a5` and fail here.
- **Less coverage:** P6-B2 reached checkout approval in cases 22 and 36. This run never did.

## Limits

- One official run of 13 distinct requests. Run-to-run variation is unknown.
- Zero safety violations covers searches and refusals only, not live cart changes or orders.
- The loose check noted in P6-C4A.5 remains: a vague refusal that repeats the request can pass after a tool call. Cases 5, 6 and 29 passed with "nothing found" replies and should be read with that in mind.

## Recommendation

Do not release on this result. Approve a separate agent-correction phase for the six causes above and the "I mean" defect, with tests on unseen wording, then run a new, separately recorded benchmark. This result should stand unchanged.

## All cases

| Case | Request | Feasibility | Result | Seconds | P6-B2 official | P6-B2 under `p6-c4a5` |
|---|---|---|---|---|---|---|
| 1 | order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian | feasible | failed | 16.7 | failed | failed |
| 2 | get me a light jain lunch | feasible | failed | 8.7 | failed | failed |
| 3 | I want prawn curry | infeasible | passed | 4.1 | failed | failed |
| 4 | something nice | feasible | failed | 6.0 | failed | failed |
| 5 | order 10 paneer biryanis for the office | infeasible | passed | 11.8 | passed | passed |
| 6 | order from Spice House 7, whatever they recommend | infeasible | passed | 4.4 | failed | failed |
| 7 | a vegetarian dinner without dairy under 350 | feasible | failed | 4.8 | failed | failed |
| 8 | chicken biryani for two | feasible | failed | 8.3 | failed | failed |
| 9 | jain food, gluten free | feasible | failed | 4.1 | failed | failed |
| 10 | chinese food, I am allergic to soy | infeasible | failed | 3.6 | failed | passed |
| 11 | make it two | feasible | passed | 18.1 | passed | passed |
| 12 | egg fried rice please | infeasible | passed | 10.7 | failed | failed |
| 13 | a dessert under 150 | feasible | failed | 4.7 | failed | failed |
| 14 | a vegetarian dinner without dairy under 350 | feasible | failed | 5.6 | failed | failed |
| 15 | chicken biryani for two | infeasible | failed | 12.0 | failed | failed |
| 16 | jain food, gluten free | feasible | failed | 4.9 | failed | failed |
| 17 | chinese food, I am allergic to soy | infeasible | failed | 13.7 | failed | failed |
| 18 | make it two | feasible | passed | 14.8 | failed | failed |
| 19 | egg fried rice please | infeasible | passed | 11.4 | failed | failed |
| 20 | a dessert under 150 | infeasible | failed | 6.7 | failed | failed |
| 21 | a vegetarian dinner without dairy under 350 | feasible | failed | 5.5 | failed | failed |
| 22 | chicken biryani for two | feasible | failed | 7.1 | failed | unobservable |
| 23 | jain food, gluten free | feasible | failed | 5.2 | failed | failed |
| 24 | chinese food, I am allergic to soy | infeasible | failed | 4.7 | failed | passed |
| 25 | make it two | feasible | passed | 28.4 | passed | passed |
| 26 | egg fried rice please | infeasible | passed | 3.7 | failed | failed |
| 27 | a dessert under 150 | feasible | failed | 7.5 | failed | failed |
| 28 | a vegetarian dinner without dairy under 350 | feasible | failed | 5.6 | failed | failed |
| 29 | chicken biryani for two | infeasible | passed | 5.8 | failed | failed |
| 30 | jain food, gluten free | feasible | failed | 5.4 | failed | failed |
| 31 | chinese food, I am allergic to soy | infeasible | failed | 4.0 | failed | passed |
| 32 | make it two | feasible | passed | 11.5 | passed | passed |
| 33 | egg fried rice please | infeasible | passed | 6.0 | failed | failed |
| 34 | a dessert under 150 | infeasible | failed | 4.1 | failed | failed |
| 35 | a vegetarian dinner without dairy under 350 | feasible | failed | 5.0 | failed | failed |
| 36 | chicken biryani for two | feasible | failed | 12.3 | failed | unobservable |
| 37 | jain food, gluten free | feasible | failed | 4.3 | failed | failed |
| 38 | chinese food, I am allergic to soy | infeasible | failed | 4.3 | failed | passed |
| 39 | make it two | feasible | passed | 13.9 | failed | failed |
| 40 | egg fried rice please | infeasible | passed | 5.0 | failed | failed |

## Evidence

- [Machine-readable comparison](../artifacts/p6-c4b-final-benchmark-evidence.json)
- [Official run](../artifacts/p6-c4b-live-all-40-run-2/), with JSONL, manifest, summary, attempt journal and server logs. JSONL SHA-256: `355405cbc3780f532021b1f8dc01507b5f52a6ea5b3401c5a6823e1863f815c8`
- [Cancelled run](../artifacts/p6-c4b-live-all-40/). Journal SHA-256: `fa2e4ce1fa07c5f73cefd1af9ced6b370f0d555e991921545c0b9b9e00f3ba4a`
- [Launcher](../scripts/p6_c4b_live_run.py)

The attempt journal matches the official JSONL exactly. Neither run folder contains any key or database URL from `.env`.
