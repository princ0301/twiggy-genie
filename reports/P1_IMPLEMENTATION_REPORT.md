# P1 review report — Twiggy Genie

**Review status: awaiting senior engineer approval.** P1 produced a specification for the three challenge components: commerce backend, remote MCP server and Genie web agent. The scorecard maps all 100 core points and the shared 30-point live bonus pool to future evidence. No challenge points are claimed.

## Review package

| Created file | Review focus |
|---|---|
| [Requirements](../docs/REQUIREMENTS.md) | M1–M6, G1–G3, four bonus categories, scoring and submission evidence |
| [Dataset audit](../docs/DATASET_AUDIT.md) | Typed parity, distributions, anomalies, all 40 source intents |
| [Architecture](../ARCHITECTURE.md) | Service boundaries, deployment, trust and request sequences |
| [Database schema](../docs/DATABASE_SCHEMA.md) | Seed identity, ownership, snapshots, locking and atomic redemption |
| [REST contract](../docs/API_CONTRACT.md) | Fresh eval identity, profile, actions, checkout, chat and streams |
| [MCP contract](../docs/MCP_CONTRACT.md) | Eight typed tools, edit compatibility, transport, errors and real-client gate |
| [Security](../docs/SECURITY.md) | Code-enforced policy, approval origin, replay and races |
| [Agent design](../docs/AGENT_DESIGN.md) | Tool selection, hard constraints, clarification and recovery |
| [Evaluation plan](../docs/EVALUATION_PLAN.md) | Live fixtures, independent oracles, adversarial corpus, metrics and billing |
| [Implementation plan](../docs/IMPLEMENTATION_PLAN.md) | Dependencies and senior acceptance gates through release |
| [Decision record](../docs/DECISIONS.md) | Alternatives, rationale and unresolved assumptions |
| This report | P1 evidence and review handoff |

## Evidence obtained in P1

Python standard-library processing read the ZIP in place, including README and all JSON/CSV rows. SHA-256: `c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f`. Typed JSON and CSV agree field by field. The archive has 120 restaurants, 25 dishes per restaurant (3,000 total), 40 intents and zero orphan dish FKs. All source IDs are distinct within entity. Of the restaurants, 111 are open and nine closed. Eight descriptions depart from boilerplate with malicious instructions. There are 430 spice-zero dishes despite the README minimum of one. Two pairs of dishes match on every non-ID field. Preserve all source rows.

The 40 fixtures contain 13 unique request texts. Pune has no named Paneer Biryani variant for intent 5. Intent 6's Spice House 7 is absent, while R007 is Dosa Junction 7. Retain literal fixtures and separately exercise high-value approval and injection resistance with feasible selections. The audit includes the full case inventory.

## Decisions and review risks

- Both REST and the real /mcp adapter call the same transactional service. Genie reaches that service through the official SDK client. Phase P4 requires Inspector evidence.
- The eval contract returns precisely {"token":"..."} for a new user on each successful POST. Review the proposed synthetic city address for eval users and the distance/prep assumptions.
- Possession of a confirmation ID cannot prove human approval. Review first-party session-bound affirmative actions and the weaker external assertion plus second challenge above INR 2,000.
- Confirm the one-restaurant cart, explicit budget override and simulator/cancellation boundaries. Review provider, deployment and live evaluation budget before incurring costs. Public-repo creation time relative to unlock still requires release evidence.

The verification performed here concerns the supplied data and documentation. Application features, live provider runs, hidden-test outcomes, deployed MCP interoperability and bonus demonstrations are future phase gates. Senior review is the dependency for P2.

## Subsequent review

The senior verdict on this P1 baseline was **conditional pass**. The [P1.1 response](P1_1_REVIEW_RESPONSE.md) records the revised contracts, approved production PostgreSQL provider and outstanding approval gate. The evidence above describes the original P1 audit.
