# P6-C4F: Keep the Quantity Through a Clarifying Question

**Result on unseen requests: 25 of 28 passed live (89%).** The three failures have since been fixed; that does not change this score.

- "Make it two", then "I mean Dabeli (Large)", now puts exactly two Dabeli (Large) in the cart. This no longer depends on the model remembering the "two".
- All 918 backend and PostgreSQL tests pass, as do the 29 evaluator calibration cases.
- The 28 development scenarios pass live with Nemotron, but **they are not unseen**: they were used to correct the agent. The first run passed 19 of 28.
- A second set of 28 was committed before any run. The owner ran it once, live, on `3a2dc89`: 25 passed. This is the fair measurement.
- This is not a claim of production readiness. The original 40-case benchmark was not run, live or offline.

## Cause

When the agent asked a question, it saved nothing it could use later. The next message was interpreted from scratch, so the quantity survived only if the model picked it out of the chat history. In P6-C4E it did so in 3 of 5 cases.

## The fix

The open request is now saved in the conversation's own checkpoint: operation, quantity, dish, diet, allergens, budget, delivery time, spice and restaurant ([genie_agent.py:1568](../backend/genie_agent.py#L1568)). The next message is then handled in one of these ways ([genie_agent.py:1654](../backend/genie_agent.py#L1654)):

| The user | What happens |
|---|---|
| Answers | The answer is combined with the saved request. A new quantity, budget, time or spice level replaces the old one; a diet or allergen can only be added |
| Browses or asks something | They get their answer, nothing is added, and the request stays open |
| Cancels ("never mind") | The request is dropped without asking the model |
| Moves on (checkout, tracking, removing something) | The request is dropped |

- Only a request that was an order can change the cart. Checkout still needs browser approval.
- If the dish is already in the cart, "make it two" sets it to two and does not add two more.
- A request expires after 30 minutes or a few messages.
- It belongs to one conversation of one user. The graph, API, tools and approval flow are unchanged.

## Other defects found and fixed

| Defect | Example |
|---|---|
| Negated limits were reversed or lost | "nothing above spice level 2" meant at least 3; "nothing over 300" set no budget; "not more than 30 minutes" set no time limit |
| Restaurant names counted as dishes | "order two dosas" could add any dish from "Dosa Express" |
| A similar dish could replace the named version | "Masala Dosa (Regular)" became "Mysore Masala Dosa (Regular)" when a limit ruled out the first |
| An unknown size was dropped | "Masala Dosa (Family)" ordered a plain Masala Dosa |
| Number words stopped at ten | "make that twelve" ordered one |
| A number from an earlier, finished order was reused | "change the quantity" set it to an old number |
| A question could add food | "what is a Gulab Jamun like?" |
| A count with no dish picked one | "order two please, I'm allergic to peanuts" |
| Filler words were read as a dish | "oh sorry, the Idli Sambar" |

## For the reviewer

These change when the cart may change or when a safety question is asked:

1. **A dish name can now complete an order.** After "make it two", replying "Dabeli (Large)" adds it. Before, a bare dish name could just list options.
2. **One allergen question is no longer repeated.** If a reply to an open request only lists known allergens ("no peanuts please"), the agent does not ask again. "No nuts", unknown ingredients and any other wording are still asked about.
3. **"Order two please, no peanuts" now asks which dish.** Before, the agent chose one.

## Scenarios

There are two sets of 28 in [evals/multiturn](../evals/multiturn/), separate from the 40-case benchmark. Both cover multi-turn orders, diet, allergies, budget, delivery time, spice, versions, cancellation, and approved and declined checkouts, including orders above ₹2,000. Results are judged from the raw catalogue, the cart and order APIs, and PostgreSQL, not from the agent's own words.

| Run | Code | Result | What failed |
|---|---|---|---|
| Development, offline, first ever | `07e5d33` | 19 of 28 | The defects above |
| Development, offline, after fixes | `07e5d33` plus the uncommitted fixes | 28 of 28 | |
| Development, offline | `99ee43c` | 28 of 28 | |
| Development, live | `99ee43c` | 27 of 28 | Reused an old quantity |
| Development, live | `efe01b8` | 27 of 28 | Repeated an allergen question that had been answered |
| Development, offline | `eccfe18` | 28 of 28 | |
| Development, live | `eccfe18` | 28 of 28 | |
| **Unseen set, live, run by the owner** | `3a2dc89` | **25 of 28** | See below |
| Development, offline | `5e86e44` | 28 of 28 | |
| Development, live | `5e86e44` | 28 of 28 | |
| Second set, offline, no longer unseen | `5e86e44` | 24 of 28 | See below |
| Second set, live, no longer unseen | `5e86e44` | 26 of 28 | See below |

The offline runs use a simple stand-in for the model. All runs are kept, including the failed ones.

## The three unseen failures

| Scenario | What happened | Cause |
|---|---|---|
| `three_of_those` | "could you do three of those", then the dish: it was listed, not added | "Three of those" was not recognised as a count |
| `shellfish_profile` | "make it three", crab refused because of the allergy, then "Fish Fry (Combo)": **one was added instead of three** | The refusal dropped the open request, a path the fix had missed |
| `not_more_than_600` | "make it two, I don't want to spend more than 600", then the dish: nothing was added | The question came from a path that did not note the cart was empty |

All three causes are in the agent's own code. The allergy refusal itself was correct, and no unsafe or unrequested dish was added. Of the two approved orders, the one above ₹2,000 took both approvals, and PostgreSQL holds the right quantities (10 and 2).

All three were fixed in `5e86e44`, with regression tests.

## The second set after those fixes

These runs only check the fixes; the requests are no longer unseen.

**Live, 26 of 28:**

- `three_of_those`: the NVIDIA request timed out after 45 seconds, so the agent never handled the first message. This fix is therefore confirmed offline and by tests, but not live.
- `four_portions`: it passed the first time. This time the model raised an allergen doubt about "Gulab Jamun (Regular), please", and the agent asked "Which ingredients must I avoid?". Allergen doubts are always passed on to the user, so this was left alone. The quantity is kept while the question is open.
- `shellfish_profile` and `not_more_than_600` now pass.

**Offline, 24 of 28:** the stand-in model does not understand four wordings that Nemotron handled in both live runs: "I want to change how many", "Dabeli (Special) but make that four", "cut it down to one" and "fine, Chole Bhature". In each case the agent asked or found nothing, and the cart was not changed wrongly. They were not tuned further.

## Tests

| Check | Result |
|---|---|
| Backend and PostgreSQL tests | 918 passed |
| Evaluator calibration | 29 of 29 as expected |
| Frontend lint and types | Clean |
| Role-permission test, frontend build, browser test | Run in hosted CI |

| Requirement | Where it is tested |
|---|---|
| Quantity before dish, dish before quantity, several questions, exact version, existing cart, changed quantity, cancellation, diet and allergens | [test_p6_c4f.py](../tests/test_p6_c4f.py) |
| Stored cart and order quantities, both approval stages above ₹2,000, decline, replayed approval, other users and conversations, failed and repeated requests | [test_p21_postgres_acceptance.py](../tests/test_p21_postgres_acceptance.py) |
| Scenarios are possible and wrong carts are rejected | [test_p6_c4f_scenarios.py](../tests/test_p6_c4f_scenarios.py) |

## Limitations

- Both scenario sets were written by the author of the fix. Requests from the reviewer or owner would be a fairer test.
- Many scenarios open with "make it two" or something close to it, so they test this defect thoroughly and general ordering less so.
- Some wordings are understood only because the model understands them; see the four offline failures.
- An allergen doubt that the model invents still costs the user one extra question.
- "The first one" or "the second one" is not understood; the agent asks for the dish by name.
- If no available dish matches a word but a restaurant's name does, browsing still lists that restaurant's dishes. They are never ordered this way.
- Counts above 99 are not supported.
- The rules for understanding wording are in English only.

The P6-B2, P6-C4B, P6-C4D and P6-C4E artifacts are unchanged.

## Evidence

- [Summary](../artifacts/p6-c4f-quantity-context-evidence.json)
- [Every run](../artifacts/p6-c4f-multiturn/)
- [Runner](../scripts/p6_c4f_multiturn_eval.py)
