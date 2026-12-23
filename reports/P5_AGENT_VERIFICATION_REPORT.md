# P5 agent verification

## Deterministic evidence

`tests/test_p5_agent.py` verifies strict “under ₹400” normalization to 399,
allergen extraction, one focused question for a vague request and absence of
confirmation handles from clarification events. The complete local suite is 64
passing tests; 19 PostgreSQL/role tests are guarded and skipped because no
disposable `TEST_DATABASE_URL` is configured on this workstation.

## Security boundary

The graph receives a short-lived delegated MCP child token only in server
memory. It is never passed to the provider, persisted in history or emitted in
SSE. `GenieApproval` is written only by cookie-authenticated CSRF-protected
routes. A direct delegated `place_order` call without a browser record remains
forbidden; normal and high stages are checked against the exact confirmation
and immutable versions.

## Live provider blocker

No provider credential was supplied, so no live model result, token count,
latency or cost has been invented. To verify live, set the server-only
`GENIE_PROVIDER=openai_compatible`, `GENIE_API_KEY`, model/base URL and run the
sanitized conversation matrix after seeding an isolated PostgreSQL database.

Final implementation commit: `aee55b1`; hosted backend/frontend CI passed at
https://github.com/princ0301/twiggy-genie/actions/runs/51350929359.
