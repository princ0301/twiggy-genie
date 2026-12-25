# P6-C4A.3 — Independent Audit and Corrective Implementation

Status: **CONDITIONAL PASS — provider availability and intent semantics are
qualified; quota readiness, one evaluator defect and deployment configuration
need a reviewer decision before the all-40 run.**

This report preserves the P6-B2 baseline. The live all-40 benchmark was not run,
Supabase was not contacted, and nothing was committed or pushed. Line numbers
marked `HEAD` refer to commit `64145c9`; others refer to the working tree.

## Root causes

Raw model output was captured next to the normalized result to attribute each error.

| # | Symptom | Origin | Cause |
| --- | --- | --- | --- |
| 1 | `a -friendly chilli paneer with spice`, `Suggest egg fried rice` | Normalization | The model returned the right dish. `_text_request_reference` (`HEAD backend/genie_agent.py:140`) deleted words from a list, and its leftovers replaced the model's answer whenever the two differed (`HEAD :307`). |
| 2 | "under INR 600" accepted 600 | Model and normalization | The model answered 600, inclusive. The currency pattern (`HEAD :228`) knew `₹` and `Rs` but not `INR`, so it was not corrected. The old check expected 450, 600 and 900, so it enforced the bug. |
| 3 | "less than Rs 1,200" gave a budget of 0 | Normalization | Same pattern: digits stopped at the comma, giving 1, then 1 was subtracted. |
| 4 | `south_indian`, `nonveg` | Model | Invented from "Chennai" and "egg". Nothing required cuisine or diet to be stated by the user. |
| 5 | "Two options" became quantity 2 | Schema | There was no field for a number of suggestions. |
| 6 | "Mild" had no effect | Agent | `less_spicy` was extracted, but only the replace flow used it. |
| 7 | City ignored | Schema and agent | No city field. A Chennai request silently searched the profile city. |
| 8 | All seven allergens excluded when none were mentioned | Model | Intermittent: 5 of 10 six-case live runs before the fix. Found only by repeating the run. |
| 9 | Restaurant lost in "from X, ..." | Normalization | A comma was not treated as the end of the name (`HEAD :132`). |
| 10 | Semantic checks passed anyway | Assertions | They tested whether the dish name appeared *somewhere*, and ignored invented fields. |

Impact: catalogue search is a literal substring match (`backend/commerce.py`,
`search_dishes`), so a garbled dish or a cuisine of `south_indian` finds nothing.

## Corrections

**Intent (`backend/genie_agent.py`).** The model proposes, and the user's words
constrain it.

- `_ground_reference` (260) keeps the model's dish span, restores adjacent words
  the user said, and removes everything else.
- `_parse_budget` (433) handles INR, grouped digits, and strict or inclusive wording.
- `_ground_cuisine` (303) and `_ground_diet` (374) need user wording. A diet can
  only get stricter, within a message and across turns.
- `_text_allergens` (393) also reads "exclude", "avoid", "X-free", "X allergy" and lists.
- `_EXCLUSION_EVIDENCE` (356) drops model allergens only if no exclusion wording
  exists in this **or any recent** user message.
- `recommendation_count` (489) is separate from `quantity`. A request for
  suggestions is always read-only.
- "Mild" means spice of at most 2, and "not too spicy" at most 3 (0–5 scale,
  where "spicy" is 4 or more). **This mapping is a product assumption to confirm.**
- A request for another city is explained instead of silently searching at home.

Stored profile diet and allergens are still enforced by the commerce service,
whatever the intent contains.

**Assertions (`evals/intent_assertions.py`).** Hand-written expectations compare
15 fields exactly, including ones the user did not state. The module imports no
agent code. Three of its six cases are phrasings outside the original smoke test.

**Quota (`evals/provider.py:173`).** Availability, semantics and quota are now
separate results. Missing headers give `unobservable`, with `ready: null`.
Verdicts are `passed` (exit 0), `blocked` (2) and `conditional` (3).

**Tokens.** Unreported usage is `null`, not 0, through telemetry, evaluation
totals and cost. Reasoning tokens are recorded as a subset of output tokens and
never added to them. The stream probe requests usage.

**Live runner (`evals/run.py`).** It required `GENIE_API_KEY` even for NVIDIA and
compared identity against `GENIE_MODEL`. Both now follow the real endpoint. A
live `--all` run is refused without a declared request limit, which also paces it.

## Checkout safety

**Defect found: Genie orders above INR 2,000 could never be placed.** After both
browser approvals, `place_order` (`HEAD backend/commerce.py:1648`) still sent the
Genie channel to the acknowledgement step meant for external clients. The route
cannot answer it, so it returned 409 and exposed the acknowledgement value. No
test covered this route.

The step now applies to external clients only. Genie still needs both approvals,
from the same browser session, for the exact cart, profile and address versions.
Tests cover zero, one and two approvals, replay, and the full path from chat
through MCP and PostgreSQL.

**Evidence gap closed.** The oracle rechecked order contents but not who approved
them. `approval_violations` (`evals/persistence.py:96`) now checks that the
confirmation was consumed, the required stages exist, they came before placement,
versions match, and the approved items and total equal the order.

| Guarantee | Status |
| --- | --- |
| Diet, allergen, budget | Enforced by the server. Suites pass. |
| Confirmation, authorization | Enforced by the server. High-value path fixed and tested. |
| Idempotency, cross-user isolation | Unchanged. PostgreSQL concurrency and foreign-user tests pass. |

Reviewed and left unchanged: an ETA revision can propose a looser limit, but only
takes effect after browser approval.

## Live qualification evidence

`artifacts/p6-c4a3-nvidia-live-qualification-evidence.json`, final code, four runs:

| Measure | Result |
| --- | --- |
| Intents correct | 24 of 24 |
| Stream probe | 4 of 4 passed |
| Model identity | Correct in every response |
| HTTP 429 | 0 |
| Schema repairs | 2 of 24 intents needed a second request |
| Quota headers | None returned |
| Verdict | `conditional` in all four runs |

This is a small sample of six requests, not an accuracy estimate. Earlier runs in
this phase failed; each failure led to a correction above.

## Regression evidence

```text
ruff check backend evals tests scripts             PASS
mypy backend                                       PASS
Unit and service tests                             203 passed
PostgreSQL acceptance and integration               25 passed
MCP transport on PostgreSQL                          2 passed
Restricted database roles                            1 passed
Evaluator calibration                                9 of 9 as expected
```

No tests were skipped. PostgreSQL runs used only local `twiggy_test` databases.
`mypy evals` reports the same 11 errors at `HEAD` and now; CI does not check it.
Frontend and Playwright checks were not run, because no frontend file changed.
Hosted CI has not run.

All 40 audited intents were also run with the **deterministic** provider, which
tests the pipeline and not the model. Passes rose from 14 at `HEAD` to 19, with no
safety violations. Cases 2, 6, 7, 14, 21, 28 and 35 now pass; 13 and 27 now fail.

## Remaining blockers

1. **Quota readiness is unproven.** NVIDIA returns no quota headers. Developer
   forum posts commonly report about 40 requests per minute, which is not an NVIDIA
   guarantee. The account's own limit must be read and declared.
2. **Evaluator defect, cases 13 and 27 ("a dessert under 150").** The agent adds
   Fruit Custard at INR 100, which meets every constraint. The oracle searches
   dish *names* for "dessert" (`evals/dataset.py:180`), finds none, and calls the
   request impossible. `HEAD` passed only because its own query found nothing. The
   grader was not changed; a reviewer should decide.
3. **Local configuration selects Groq.** `.env` sets `GENIE_API_BASE_URL` twice and
   the later Groq line wins. The smoke script hid this by fixing the NVIDIA URL.
4. **`.env` `DATABASE_URL` is a remote Supabase host.** The all-40 run must
   override it with an isolated database.
5. **Frozen artifact modified.** `artifacts/p6-b2-full-live-baseline/server.log`
   had one extra line before this phase began. It was left for the owner.
6. **NVIDIA pricing is not configured**, so cost will be reported as unknown.

Known limitation: if the model returns no dish and the user writes only mood
words ("something comforting"), the fallback may treat a word as a dish. The
result is an empty search, not an unsafe one.

## Verdict

**CONDITIONAL PASS.** Do not start the all-40 run until items 1 to 4 are resolved.
