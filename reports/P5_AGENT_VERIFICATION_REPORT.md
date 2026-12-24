# P5 agent verification

## Deterministic evidence

`tests/test_p5_agent.py` verifies strict “under ₹400” normalization to 399,
allergen extraction, one focused question for a vague request and absence of
confirmation handles from clarification events. The complete local suite is 66
passing tests; 19 PostgreSQL/role tests are guarded and skipped because no
disposable `TEST_DATABASE_URL` is configured on this workstation.

## Security boundary

The graph receives a short-lived delegated MCP child token only in server
memory. It is never passed to the provider, persisted in history or emitted in
SSE. `GenieApproval` is written only by cookie-authenticated CSRF-protected
routes. A direct delegated `place_order` call without a browser record remains
forbidden; normal and high stages are checked against the exact confirmation
and immutable versions.

## P5.1 live provider evidence

The existing local `.env` supplied `GENIE_API_KEY` without exposing its value.
The sanitized Groq check validated `openai/gpt-oss-120b` with strict budget
normalization (`399` for under ₹400), peanut exclusion, 498 input tokens, 301
output tokens, zero retries and zero validation failures. Full commerce/browser
scenarios remain blocked until an isolated seeded backend stack is running.

Final implementation commit: `9770dc5`; hosted backend/frontend CI passed at
https://github.com/princ0301/twiggy-genie/actions/runs/51351473403.
