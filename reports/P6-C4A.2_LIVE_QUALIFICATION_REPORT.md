# P6-C4A.2 — NVIDIA Live Qualification

Status: **CONDITIONAL — guarded PostgreSQL and regression gates passed; NVIDIA
live qualification remains blocked at the provider network boundary**.

This report preserves the P6-C4A baseline and does not run the all-40 benchmark
or contact Supabase.

## Environment and guarded database

The isolated PostgreSQL endpoint was reachable on `localhost:55432`. The exact
guarded command was:

```text
$env:COOKIE_SECURE='false'
$env:APP_ENV='test'
$env:TEST_DATABASE_URL='postgresql+psycopg://twiggy_test:twiggy_test@localhost:55432/twiggy_test'
pytest -q --basetemp .pytest-tmp-c4a2-guarded \
  tests/test_p21_postgres_acceptance.py tests/test_mcp_transport.py \
  tests/test_p21_security.py tests/test_p4_mcp_contract.py \
  tests/test_p3_commerce_service.py tests/test_p3_policy.py
```

Result: **80 passed in 96.60s**, with no Supabase access.

## NVIDIA diagnostics

The diagnostic runner used a configurable 60-second timeout, `trust_env=False`,
zero retries and the configured model `qwen/qwen4-35b-a3b`. It first sent the
original streaming payload (`stream=true`, `max_tokens`, JSON request and
`chat_template_kwargs.enable_thinking`) and then sent all three novel requests
through the production `OpenAICompatibleProvider.extract` payload.

Evidence: [`artifacts/p6-c4a2-nvidia-live-qualification-evidence.json`](../artifacts/p6-c4a2-nvidia-live-qualification-evidence.json)

The stream probe failed with a sanitized `ConnectError` after 151.29 ms, with
no HTTP status, response chunks or rate-limit headers. All three actual agent
payloads independently failed with `UPSTREAM_NETWORK_ERROR` and zero retries:

| Case | Result | Requests | Latency ms | Tokens | Response model | Headers |
| --- | --- | ---: | ---: | ---: | --- | --- |
| South Indian breakfast | BLOCKED | 1 | 36.25 | 0/0 | unavailable | none |
| Jain chilli paneer | BLOCKED | 1 | 35.39 | 0/0 | unavailable | none |
| Egg fried rice | BLOCKED | 1 | 37.82 | 0/0 | unavailable | none |

Because NVIDIA returned no HTTP response, semantic intent checks, model
identity, token usage and provider rate limits cannot be claimed as qualified.
No reasoning content, response body, credentials or approval handles were
recorded.

## Source corrections

1. NVIDIA credential routing now requires the exact hostname
   `integrate.api.nvidia.com` and the `https` scheme. Look-alike hosts do not
   receive `NVIDIA_API_KEY`; plaintext NVIDIA URLs fail closed.
2. Provider latency is recorded for network failures as well as HTTP responses.
3. Persisted order evidence now carries the non-secret approved checkout
   constraints from the confirmation summary. The independent oracle rechecks
   order diet intersection, allergens, budget, spice, ETA, catalogue identity,
   quantities, prices and totals against those approved constraints.

## Regression and quality evidence

```text
ruff check backend evals tests scripts                         PASS
mypy backend                                                    PASS
pytest -q tests/test_p51_agent.py tests/test_p6_evaluation.py  67 passed
pytest -q                                                       134 passed, 27 skipped
```

The focused regressions include exact HTTPS hostname routing, network-failure
latency telemetry and persisted-order validation against approved checkout
constraints. The full local suite's skips are the existing environment-gated
role/database tests; the guarded PostgreSQL suite above supplies the available
database evidence.

## Remaining blockers

- NVIDIA Build did not return an HTTP response from either the original stream
  payload or the actual agent payload. Live semantic, identity, usage and
  rate-limit qualification remains BLOCKED.
- NVIDIA pricing/quota availability is unknown until the endpoint returns
  usage and sanitized headers.
- Public deployment qualification, the all-40 benchmark and merge remain out
  of scope.
