# P3-Final Acceptance Evidence Report

## Scope and decision boundary

This report closes the P3 commerce-engine acceptance evidence gate on
`p3-commerce-engine`. It adds regression and guarded PostgreSQL acceptance
tests only. No P4 MCP commerce registration, Genie implementation, or
destructive Supabase operation was performed. PR #2 remains open and
unmerged.

## Finding-by-finding evidence matrix

| Requirement | Exact evidence | Persisted-state assertions | Result |
|---|---|---|---|
| Concurrent duplicate placement | `test_p3_final_concurrent_duplicate_placement_and_request_recovery` | One `Order`, one `MutationReceipt`, consumed `Confirmation`; both callers receive the same order id | PASS |
| Request-id recovery | Same test; `test_cart_request_id_replay_and_conflict_are_durable` | Replayed result references the original cart/order; conflicting digest is rejected | PASS |
| Approval versus placement | `test_p3_final_approval_and_decline_races_are_atomic` | At most one order; approval/placement outcome is committed atomically | PASS |
| Decline versus placement | Same test | Confirmation is either revoked or consumed; zero or one order, never a partial state | PASS |
| Cart mutation versus placement | `test_p3_final_confirmation_boundaries_foreign_expired_reused_and_cart_race` | Cart version advances and at most one order exists; stale participant receives a domain error | PASS |
| Concurrent lifecycle workers | `test_p3_final_concurrent_workers_and_cancellation_have_one_terminal_path` | Exactly one contiguous status-event sequence `[1,2,3,4,5]`; final state is `DELIVERED` | PASS |
| Cancellation versus lifecycle | Same test | Final state is `CANCELLED` or a valid progressing lifecycle state; event sequence remains contiguous | PASS |
| Constraint revision | `test_p3_final_policy_revision_budget_authorization_and_genie_denial` | Canonical `Cart.active_constraints.max_total` is persisted at the revised value | PASS |
| Authorized default budget override | Same test | Authorized override is persisted and reflected in effective constraints | PASS |
| Unauthorized relaxation and delegated Genie denial | Same test; `test_genie_cannot_place` | Explicit cap cannot be widened; Genie receives `FORBIDDEN` and creates no order | PASS |
| INR boundaries | `test_p3_final_confirmation_boundaries_foreign_expired_reused_and_cart_race`; `test_browser_high_value_requires_second_approval`; `test_high_value_boundary_and_low_value_ack_rejection` | INR 2,000 places without high-value escalation; INR 2,001 requires the issued acknowledgment/approval | PASS |
| Expired, foreign and reused handles | Same boundary test; `test_confirmation_is_bound_to_originating_session` | Expired, foreign-user and consumed handles are rejected; no unauthorized order is persisted | PASS |
| Cookie CSRF and cross-user isolation | `test_p3_final_cookie_csrf_and_cross_user_isolation` | Missing/wrong CSRF are rejected; valid CSRF mutates only the owner cart; foreign confirmation placement is rejected | PASS |
| Idempotent cart mutation and failed replacement recovery | `test_cart_request_id_replay_and_conflict_are_durable`; `test_replacement_overflow_rejects_without_changing_cart` | Same request is applied once; conflicting reuse and overflow replacement are rejected without an extra mutation | PASS |
| Confirmation recovery after session recreation | `test_confirmation_handle_recovers_after_session_recreation` | Durable encrypted handle remains discoverable after a new SQLAlchemy session | PASS |

## Exact verification commands and actual results

All destructive database commands below targeted the local disposable
PostgreSQL database `twiggy_test`; none targeted Supabase.

```text
.venv\Scripts\pytest.exe -q tests/test_p21_postgres_acceptance.py
15 passed

.venv\Scripts\pytest.exe -q --basetemp E:\twiggy-genie\.pytest-temp-final
60 passed, 1 skipped

.venv\Scripts\pytest.exe --cov=backend --cov-report=term-missing --cov-report=json -q --basetemp E:\twiggy-genie\.pytest-cov-final3
68 passed, 1 skipped

.venv\Scripts\ruff.exe check backend scripts tests
All checks passed

.venv\Scripts\mypy.exe backend
Success: no issues found in 14 source files

pnpm --dir apps/web lint
pnpm --dir apps/web typecheck
pnpm --dir apps/web build
All three completed successfully
```

The one local skip is `tests/test_role_permissions.py` because
`ROLE_TEST_DATABASE_URL` was intentionally not configured on this workstation.
Hosted CI provisions and runs the restricted-role test.

Migration verification ran with `scripts.verify_disposable_database` before
each destructive step:

```text
alembic upgrade head
alembic upgrade 0001_foundation
alembic upgrade head
alembic downgrade 0001_foundation
alembic upgrade head
alembic downgrade base
alembic upgrade head
python -m backend.seed
```

The sequence completed successfully and seeded 120 restaurants, 3,000 dishes
and 7 allergens.

## Coverage and uncovered-line inspection

The latest complete local run measured:

| Scope | Coverage |
|---|---:|
| Overall `backend` | **85%** |
| Focused `backend/commerce.py` module | **83%** |

The remaining `backend/commerce.py` uncovered lines are concentrated in
catalogue/filter edge cases, malformed-input branches, optional REST-only
helpers and defensive error paths (the coverage report listed 117 missed
statements). The security-sensitive P3 branches exercised by this gate are
the confirmation/session binding, request-id replay/conflict, high-value
acknowledgment, revision/override authorization, cart-version races, lifecycle
locking and cancellation paths. The module-wide 90% target is not claimed;
additional tests would be needed for the non-critical catalogue and REST edge
branches without weakening the evidence standard.

## Commits and hosted verification

Implementation/test commit: `15ca8e9c650f068ceb355e1447939e70263f5816`.

GitHub Actions run #20 passed on the pull-request merge ref:

https://github.com/princ0301/twiggy-genie/actions/runs/51128837940

The hosted backend job passed migration verification, backend lint, mypy,
secret scan, 68 backend tests with 85% coverage, and the restricted-role test
(1 passed). The hosted frontend job passed `pnpm lint`, typecheck and build.
The PR remains open and unmerged.

## Remaining deployment limitations

- P4 MCP commerce tool registration and Genie remain intentionally deferred.
- Supabase plan limits, production connection availability, TLS verification,
  pooler mode and backup/restore drills remain deployment gates.
- Local Windows cannot replace hosted independent-session PostgreSQL evidence;
  the guarded tests are designed to run against the CI PostgreSQL service.
- The restricted-role test requires CI role provisioning and is therefore an
  expected local skip when `ROLE_TEST_DATABASE_URL` is absent.

Await final senior engineering approval. Do not merge PR #2 or start P4.
