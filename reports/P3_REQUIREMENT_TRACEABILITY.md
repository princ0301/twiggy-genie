# P3/P3.1/P3.2/P3-Final requirement traceability

| Area | Implementation | Evidence / status |
|---|---|---|
| Catalogue and search | `search_restaurants`, `get_menu`, `search_dishes`; stable ID ordering, city/open/ETA constraints, hidden descriptions and full-catalogue ranking | Pure policy plus guarded PostgreSQL acceptance |
| Deterministic policy | `effective_constraints`, authoritative allergen checks, diet intersection, union exclusions, integer totals and strict quantities | `tests/test_p3_policy.py` passed |
| ETA | Haversine, fixed travel speed, parallel preparation and null cross-city ETA | Policy regressions passed |
| Cart service | Add/set/remove/replace/reset, owner locks, version checks, rollback and receipts | Service regressions plus guarded integration |
| Constraint persistence | Ordinary mutations preserve or tighten canonical budget, ETA, spice, diet and allergen restrictions; default overrides stay distinct | P3.2 persistence regression and guarded PostgreSQL test |
| Constraint revisions | Purpose/session/version binding, exact proposals and delegated-credential rejection | Service and REST routes |
| Preview integrity | Encrypted durable handle, canonical item/price/quantity/total/address/constraint snapshot and profile/cart/address versions | P3.1 stale-price/address/profile/quantity/closed regressions |
| High-value confirmation | External acknowledgment retry excludes ack from request digest; browser uses distinct normal/high approvals without external ack | P3.1 service and guarded PostgreSQL tests |
| Atomic placement | Owner/cart/receipt/confirmation locks, complete snapshot revalidation, item/timing/address snapshots, cart clear and idempotent receipt | Service and guarded PostgreSQL tests |
| Lifecycle simulator | Absolute immutable timing snapshots, `SKIP LOCKED`, monotonic catch-up sequence, cancellation and terminal deadline clearing | P3.1 frozen-clock service/PostgreSQL tests |
| CSRF and pending actions | Cookie CSRF on every authenticated mutation; GET pending is read-only; explicit challenge POST mints nonces | API route audit and security suite |
| Durable recovery | AES-GCM encrypted confirmation and high-ack handles; no process-local sole recovery path | Session recreation regression |
| Confirmation integrity | Approval/decline lock ordering, exact decline nonce binding and session-isolated pending actions | P3.2 service regressions and guarded PostgreSQL acceptance |
| Replacement integrity | Reject projected quantities above 99 without truncation or partial cart writes | P3.2 replacement boundary regression |
| Database engineering | Forward migrations `0003_p3_commerce` and `0004_p31_integrity`, scoped grants and private schema | Offline migration plus hosted upgrade/downgrade/re-upgrade passed |
| PostgreSQL concurrency acceptance | Independent-session placement, request replay, approval/decline, cart mutation, worker and cancellation races with bounded barriers | `tests/test_p21_postgres_acceptance.py`: 15/15 guarded tests passed locally; persisted orders, carts, confirmations, receipts and status events inspected |
| Deterministic authorization acceptance | Constraint revision, authorized default override, explicit-cap relaxation denial, Genie denial, INR 2,000/2,001 boundaries, expiry/foreign/reuse, CSRF and cross-user isolation | Named P3-Final acceptance and service tests; all passed |
| Idempotency and recovery acceptance | Cart request replay/conflict, lost placement recovery, failed replacement preservation and session-recreated confirmation recovery | Named service and PostgreSQL tests; all passed |
| Acceptance coverage | Pure policy, service stale-preview/high-value/recovery/lifecycle tests and guarded PostgreSQL tests | Local: 68 passed, 1 expected role-test skip; hosted run #20: 68 backend tests passed and restricted-role test passed; no Supabase destructive tests |
| Quality gates | Ruff, mypy, full local pytest, guarded PostgreSQL acceptance, migration verification and frontend checks | Hosted [run #20](https://github.com/princ0301/twiggy-genie/actions/runs/51128837940) passed; overall backend coverage 85%, focused `backend/commerce.py` coverage 83%; uncovered non-critical catalogue/REST branches remain |
| Scope boundary | MCP commerce registration, Genie, LangGraph, voice, group orders and bonus work remain deferred | No P4 implementation started |
