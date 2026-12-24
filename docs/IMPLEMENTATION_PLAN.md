# Implementation roadmap

P1 ends at senior review. Every later phase requires the preceding gate, a report of actual evidence and independent senior approval before the next phase starts. Phase numbers are delivery milestones, not scoring categories.

| Phase and dependencies | Build scope | Acceptance gate and evidence |
|---|---|---|
| P1 architecture (conditional pass) | Brief traceability, source audit, contracts, data/security/agent/eval designs | Twelve review documents, source counts and parity verified, decisions and contradictions recorded. Senior engineer accepts or requests revisions. |
| P2 foundations (P1.1 senior approval) | Repository provenance check, lockfiles, Compose Postgres, migration and seed, auth/profile/address, fresh eval users | Clean install and migration from empty DB; seed twice, preserve all IDs/counts and zero duplicate rows; test unique identities under concurrency, login and isolation. Confirm public repo created after unlock before submission. |
| P3 commerce and policy (P2) | Shared catalogue, ETA, constraints, cart edits, approvals, atomic checkout, cancellation and simulator; REST and streams | pytest policy boundaries, PostgreSQL lock/race tests, frozen-clock lifecycle and SSE replay. Equal-to/above cap, closed after preview, stale/foreign/reused handle and prior-address denials verified. |
| P4 remote MCP (P3) | Mount SDK, schemas, per-request bearer auth, redaction and discovery | External Inspector trace with all eight mandatory tools and three extensions, external high-value challenge, two-user isolation, REST/MCP parity, deployable HTTPS smoke. Freeze contract fixtures. |
| P5 Genie and web (P4) | Implemented bounded LangGraph orchestration with deterministic CI and Groq-compatible OpenAI provider, strict intent validation, official MCP client, durable turn reservation, live authenticated SSE, authoritative browser approval/decline and responsive Next.js chat/cart UI | P5.1 evidence covers typed multi-turn routing, provider validation, Groq extraction, replacement/decline corrections and hosted quality gates. Full seeded Playwright commerce, live checkout and production Supabase qualification remain release gates. |
| P6 evaluation and hardening (P5) | Independent oracle, all 40 cases, adversarial suite, performance/cost reporting, missing-state UX | Publish reproducible measured baseline and itemized failures, fix regressions, rerun with same manifest. Safety failures block release. Review infeasible cases separately. |
| P7 live bonus (P6) | Time-aware ranking and Hinglish first, opt-in speech in/out, then group membership and participant constraints | Live supported-device voice demo, mixed-language constraints, fixed-clock suggestions, cross-user invite and organizer-only checkout tests. Rerun core safety suite. |
| P8 release and walkthrough (P7) | CI, deployed URLs, final README, recovery and operating instructions, evidence bundle | From clean public checkout run documented setup; deploy, mint two tokens and exercise Inspector and web, verify SSE through production proxy. Reviewer reproduces evaluation, reads measured README, sees actual failure/fix and working bonus demo. |

Each report identifies changed files, requirement IDs, exact verification commands/results, regressions, open risks and reviewer decision. Tests needing live credentials run only in approved environments with secret injection. Normal CI uses fixtures and a real PostgreSQL service; publish the distinction from live provider measurements. Run browser and MCP smoke checks after deployment. For a rejected gate, record findings and repeat that phase. No feature work is authorized during P1.

### P6-A evaluation infrastructure status

The `p6-evaluation-hardening` branch adds the reproducible runner, independent
catalogue oracle, sanitized JSONL/manifest output, read-only persisted-state
inspection and separate adversarial/regression suite manifests under `evals/`.
The deterministic provider check is infrastructure evidence only. P6-B live
model evaluation, agent optimization and release qualification remain
explicitly deferred until senior approval.

## Revised acceptance gates

- **P1.1 (current):** Review C01–C09 and the reproducible source audit; explicit senior approval unlocks P2.
- **Early P2 staging transport smoke:** Before the commerce build-out, lock official SDK, Inspector and negotiated protocol versions. Mount a minimal authenticated SDK endpoint behind the intended TLS proxy. Exercise initialize, tools/list, trailing slash, POST/GET, Accept, Origin, expiry and session isolation from Inspector and an automated HTTP client. Record redacted evidence. Repeat against complete tools in P4.
- **P2 database foundation:** Initialize isolated Docker dev/CI databases and rehearse release migrations and seed with the intended roles. Verify the actual Supabase plan's connection limits, remaining slots, network path, TLS hostname verification, disabled Data API, grants and backup options before production deployment. Budget pools across replicas and release overlap. Keep credentials role- and environment-specific. Rehearse migrations and restore against isolated staging. [Database runbook](DATABASE_SCHEMA.md)
- **P3–P5:** Prove normal and high-value checkout, two-step MCP overrides/revisions, retained lines after profile edits, exact ETA boundary, full-catalogue candidate search, lost-response recovery and accessible preview expiry. Use the [regression matrix](EVALUATION_PLAN.md).
- **Release:** Record redacted capacity and TLS checks, selected Supabase mode, backup retention, restore-drill timings and evidence of preserved locks and FK constraints. Destructive suites run only on disposable databases. Senior review still gates each phase.
