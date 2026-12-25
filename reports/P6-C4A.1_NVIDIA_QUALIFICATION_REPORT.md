# P6-C4A.1 NVIDIA Build Provider Qualification

Status: **CONDITIONAL — implementation and regression gates passed; live NVIDIA smoke blocked**

This patch continues from P6-C4A commit `c1d606183735f9be78c2b89dbc7cf7d660d0ee45`.
It does not merge PR #5, alter the original baseline artifacts, or start the
all-40 benchmark.

## Configuration

The existing OpenAI-compatible provider now supports NVIDIA Build without a
second agent architecture:

| Setting | Value |
|---|---|
| Provider architecture | `openai_compatible` |
| Base URL host | `integrate.api.nvidia.com` |
| Model | `qwen/qwen4-35b-a3b` |
| Secret source | `NVIDIA_API_KEY` from the server environment / `.env`; value never logged or committed |
| Thinking | `chat_template_kwargs: {"enable_thinking": true}` |
| Groq | Remains selected by the existing `GENIE_API_KEY`, base URL and model settings |

NVIDIA requests use the endpoint-compatible `max_tokens` and JSON-object response
format. Groq/OpenAI-compatible requests retain their existing request shape.

## Source corrections

1. Added explicit NVIDIA secret configuration and bounded provider retry settings.
2. Selected the NVIDIA key only when the configured endpoint is NVIDIA Build;
   Groq remains configurable and does not read the NVIDIA key.
3. Parsed Qwen final JSON after removing private `<think>...</think>` blocks and
   fenced wrappers. `reasoning_content` is never emitted, persisted or included
   in evaluation evidence.
4. Recorded sanitized response model, endpoint host, token usage, latency,
   retry count and recognized rate-limit headers.
5. Long `Retry-After`/reset windows fail closed; the client never truncates a
   60-second reset to a 5-second sleep. Rate-limited/network failures also stop
   the repair loop, preventing premature duplicate requests.
6. Extended the independent safety oracle to enforce authorized persisted budget
   overrides, profile/request diet intersection, active spice bounds, ETA from
   authoritative restaurant/address coordinates, closed-restaurant eligibility,
   and exact dataset price/quantity/total checks.

## Live NVIDIA smoke

The bounded smoke runner is [`scripts/nvidia_qualification_smoke.py`](../scripts/nvidia_qualification_smoke.py).
It was configured for three novel requests and first executed with one request
to keep the external call bounded. The request reached the provider boundary but
did not return an HTTP response within the 15-second client timeout:

```text
provider=openai_compatible
endpoint_host=integrate.api.nvidia.com
configured_model=qwen/qwen4-35b-a3b
status=blocked
request_count=1
retry_count=0
rate_limit_count=0
input_tokens=0
output_tokens=0
response_model=null
rate_limit_headers={}
failure_code=UPSTREAM_NETWORK_ERROR
elapsed_ms=15276.83
```

No model result, token usage, response identity or rate-limit window was
fabricated. Because the provider returned no response headers, actual NVIDIA
rate limits remain **BLOCKED/unknown**. The complete sanitized record is
[`artifacts/p6-c4a1-nvidia-qualification-evidence.json`](../artifacts/p6-c4a1-nvidia-qualification-evidence.json).

## Regression evidence

```text
.venv\\Scripts\\ruff.exe check backend evals tests scripts        PASS
.venv\\Scripts\\mypy.exe backend                                  PASS
.venv\\Scripts\\pytest.exe -q tests/test_p51_agent.py tests/test_p6_evaluation.py
                                                                    64 passed
.venv\\Scripts\\pytest.exe -q                                     131 passed, 27 skipped
pnpm --dir apps/web lint                                            PASS
pnpm --dir apps/web typecheck                                       PASS
pnpm --dir apps/web build                                           PASS
```

The guarded PostgreSQL acceptance command was also executed with
`TEST_DATABASE_URL=postgresql+psycopg://twiggy_test:twiggy_test@localhost:55432/twiggy_test`:

```text
pytest -q --basetemp .pytest-tmp-c4a1-guarded \
  tests/test_p21_postgres_acceptance.py tests/test_mcp_transport.py \
  tests/test_p21_security.py tests/test_p4_mcp_contract.py \
  tests/test_p3_commerce_service.py tests/test_p3_policy.py
55 passed, 2 failed, 23 errors
```

This result is **BLOCKED**, not a qualification pass. Docker is unavailable and
TCP port 55432 refused connections, so the 23 database fixtures could not
initialize. The two MCP transport failures also arose from the unavailable
isolated database. No Supabase database was contacted.

The focused tests cover NVIDIA payload construction, reasoning redaction,
response-model and usage telemetry, long-reset no-retry behavior, authorized
budget overrides, diet intersection, active spice limits and ETA violations.

The pre-existing P6-C4A baseline and security evidence remain unchanged. No
Supabase database was used. The all-40 benchmark and merge remain deferred until
senior review supplies a reachable NVIDIA environment and approves the live
qualification gate.

## Remaining blockers

- NVIDIA Build did not return an HTTP response during the bounded smoke; live
  structured-intent, token, latency and rate-limit qualification is therefore
  blocked.
- The isolated PostgreSQL acceptance suite is blocked until a local PostgreSQL
  instance is available on port 55432 (or an equivalent disposable test
  endpoint is supplied).
- Actual pricing and provider quota/reset limits remain unknown until the
  endpoint returns sanitized headers and usage.
- Public deployment qualification, the all-40 benchmark and PR merge remain
  out of scope.

## Commit and hosted verification

The implementation was committed as `424cd2525dd0e4127a621bf389168ce01c4cafca`.
Hosted GitHub Actions run [51753359321](https://github.com/princ0301/twiggy-genie/actions/runs/51753359321)
completed successfully for the provider, backend, frontend and browser smoke
jobs. The run includes the corrected bounded-429 regression.
