# P3 requirement traceability

| P3 area | Implementation | Evidence / status |
|---|---|---|
| Catalogue and search | `search_restaurants`, `get_menu`, `search_dishes`; stable ID ordering, same-dish filtering, hidden descriptions, full-catalogue ranking | Pure policy suite; guarded PostgreSQL/CI acceptance pending |
| Deterministic policy | `effective_constraints`, authoritative `DishAllergen` checks, diet intersection, union exclusions, integer totals and strict quantities | `tests/test_p3_policy.py` passed |
| ETA | Haversine, radius 6371 km, 20 km/h, parallel preparation, null without same-city address | `test_eta_*` passed |
| Cart service | add/set/remove/replace/reset, owner locks, version checks, rollback-on-error and mutation receipts | `backend/commerce.py`; guarded integration pending |
| Constraint revisions | Challenge digest, actor/session/purpose/version binding, exact proposal matching; Genie cannot approve | Service and REST routes implemented; integration pending |
| Preview/confirmation | Five-minute opaque handles, durable digests, version snapshots and invalidation through version checks | Service implemented; integration pending |
| High-value protection | External first-stage acknowledgment for totals above INR 2,000; browser normal/high approval records | Service implemented; integration pending |
| Atomic placement | Locked owner/cart/confirmation validation, snapshots, first event, cart clear, unique confirmation and request-ID receipt | Service implemented; integration pending |
| Lifecycle simulator | `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, `SKIP LOCKED`, sequenced events, cancellation | `backend/worker.py`; frozen-clock integration pending |
| REST and schemas | Strict Pydantic models and documented routes/error vocabulary | Existing REST security suite plus new route registration |
| Database engineering | Forward `0003_p3_commerce`, approval table, challenge fields and scoped role grants | Offline Alembic generation passed; live migration in CI |
| Acceptance coverage | Pure policy boundaries and service-level cart/order regressions added; guarded PostgreSQL migration, seed, role and integration suites run in CI | Hosted run 11: 41 passed, no unexpected skips |
| Quality gates | Ruff, mypy, full local pytest and offline migration passed | Hosted run 11 passed; 76% backend coverage, so 90% new-critical-policy target is not claimed |
| Deliverables | README, architecture updates and this report/matrix | Complete on branch |

P3 deliberately does not claim P4 MCP registration, P5 Genie, P6 independent
40-case evaluation or production deployment qualification.
