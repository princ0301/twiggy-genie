# P6-C4A.4 — Final Benchmark Readiness

Verdict: **CONDITIONAL PASS.** All eight corrections are implemented and tested,
and Nemotron passed live qualification. Two grader rules still fail correct agent
behaviour in 9 of the 40 cases. A reviewer should decide on them before P6-C4B.

The live all-40 benchmark was not run and nothing was merged. All databases were
local and disposable, and Supabase was not contacted. Frozen baseline artifacts are
unchanged. `Before` line numbers refer to commit `dab5ff6`; the others refer to the
commit that adds this report.

## Results

| Check | Result |
| --- | --- |
| Backend, security and PostgreSQL tests | 424 passed, 0 failed, 0 skipped |
| Restricted database roles | 1 passed |
| Frontend lint, type check, build | Passed |
| Evaluator calibration | 9 of 9 as expected |
| Deterministic all-40 | 31 passed (19 in C4A.3), 0 errors, 0 safety violations, no case lost |
| Live Nemotron, final code | 5 of 5 runs, 70 of 70 cases |

The deterministic run tests the pipeline and not the model. It says nothing about how
Nemotron will score on the 40 cases.

Live runs on the final code made 70 intent requests, one per case, with no retries,
schema repairs or HTTP 429s. Every response came from `integrate.api.nvidia.com` and
named `nvidia/nemotron-3.5-lightning-30b-a3b`.

Twelve earlier live runs found defects that the unit tests had missed. Four of the
twelve failed, and each failure led to a code fix. No assertion was relaxed. The
14 live cases are fixed, so 70 of 70 shows stability on those requests and not a
general accuracy rate.

## Root causes and corrections

| # | Root cause | Correction |
| --- | --- | --- |
| 1. Dessert cases 13 and 27 | The grader looked for "dessert" inside dish names (Before `evals/dataset.py:182`). It is a restaurant cuisine, so no dish matched and both cases were scored infeasible. | `_catalogue_category` (`evals/dataset.py:175`) treats a cuisine word that appears in no dish name as a cuisine filter. It reads the catalogue and names no case. |
| 2. Strict budgets | The amount pattern read whole numbers only, so the paise in 249.50 were lost (Before `backend/genie_agent.py:433`). The grader also subtracted 1 twice, rejecting the largest valid total. | `_parse_budget` (`backend/genie_agent.py:442`) uses exact decimals. "Under 300" allows 299, "under 300.50" allows 300 and "at most 300" allows 300. |
| 3. Spice | Only fixed words were recognised (Before `backend/genie_agent.py:456, 474`). Numbers, ranges and comparisons were ignored. | `_parse_spice` (`backend/genie_agent.py:554`) handles numbers, ranges, negation and comparison. A level outside 0–5 prompts a question. |
| 4. Quantities | Only "add/another N more" changed an existing line (Before `backend/genie_agent.py:1620`). Other wording started a new search and could add a different dish. | `_parse_quantity` (`:680`) separates add, set and remove. `resolve_line` (`:1776`) never falls through to another dish. Recommendation counts never become quantities. |
| 5. Weak assertions | Query, quantity operation, budget boundary, browse-only and spice were not all checked. | `check_intent` (`evals/intent_assertions.py:177`) checks each one. The live set grew from 6 to 14 cases, and tests confirm that every single-field defect is caught. |
| 6. `spicy` / `less_spicy` errors | The model sometimes sends `null` for true/false fields, and the strict schema rejected it. That cost a second request, which was counted like a network failure. | `_null_defaults` (`backend/genie_agent.py:830`) reads `null` as the default and records it. Repairs, retries and transport failures are counted separately, and unreported reasoning tokens stay unknown. |
| 7. Approval evidence | Some approval properties were not checked, including challenge use, stage order and session ownership. | Nine checks (`evals/persistence.py:73`) cover them, and tampering tests at 300 and 2,101 INR confirm they detect changes. |
| 8. Quota | The all-40 run could only start with a declared limit, which nobody has. | `--accept-unverified-quota "<reason>"` (`evals/run.py:569`) records the owner's reason. Quota is still reported as unobservable. |

Under the override, requests are paced for at most 20 per minute. That number is our
own cautious setting and **not an NVIDIA limit**. An HTTP 429 starts a cooldown, and
three rate-limited turns in a row stop the run.

The old scoring rules remain available as `p6-b2` and reproduce the frozen baseline's
feasibility counts. New runs use `p6-c4a4`. Do not compare pass rates across the two
without rescoring.

### Recommendation requests cannot change the cart

A request for suggestions is classified as read-only from the user's words
(`_is_read_only_request`, `backend/genie_agent.py:773`). The tool client then blocks
every mutating tool for that turn (`READ_ONLY_TURN`, `:1585`), even if the model asks
for one.

## Other defects found and fixed

- **Approving a budget or constraint change returned HTTP 500.** An open read
  transaction clashed with the service's own. The old limit was also reapplied on the
  next turn (`backend/api.py`, `genie_revision_commit`).
- **"Gluten free" was refused as a request for gluten**
  (`_explicit_policy_conflict`, `backend/genie_agent.py:1037`). This cost five
  evaluation cases. Profile allergens are still enforced in search and cart.
- **"Order a veg thali" could be treated as a search** if the model said so
  (`_is_direct_order`, `:763`).
- **Unneeded questions.** The model sometimes marked a city or cuisine as unclear when
  the user had not mentioned one. Uncertainty about diet or allergens always still
  reaches the user (`_OPTIONAL_FILTER_EVIDENCE`, `:817`).

## Decisions for the reviewer

1. **Correct refusals are failed (cases 3, 12, 19, 26, 33, 40).** The user is allergic
   to the dish they ask for. The agent refuses without calling a tool, but the grader
   requires a tool call (`mcp_attempts_captured`).
2. **A correct order is failed (cases 8, 22, 36).** For "chicken biryani for two", the
   cart and order hold two portions. The recommendation event has no quantity, so the
   grader assumes one.

   Both rules were left alone because changing them loosens the grader. If they stay,
   expect these nine cases to fail in the live run whenever the agent behaves this way.
3. **Spice wording is a product assumption.** Mild is 2 or below, "not too spicy" is 3
   or below and spicy is 4 or above, on the catalogue's 0–5 scale.

## Remaining limits

- NVIDIA's quota is unknown. The owner accepted this risk, so the all-40 run could
  still be rate limited.
- `DATABASE_URL` in the local `.env` still points to Supabase. Override it for every
  evaluation.
- Model pricing is not configured, so cost is reported as unknown.
- `mypy evals` is not part of CI and had 11 existing errors when last checked.

Evidence: `artifacts/p6-c4a4-readiness-evidence.json`. Hosted CI runs after this
report is committed; see the checks on pull request #5.
