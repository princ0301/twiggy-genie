# P6-B2 Full Live Baseline Report

## Status

**BLOCKED before benchmark execution.** The P6-B2 correction freeze was completed at
`1c492c75c2d2c48f345c62b9934cde4e6f455f06`, and hosted CI passed in run
[51608355445](https://github.com/princ0301/twiggy-genie/actions/runs/51608355445).
No live-model case was started from this run, so no benchmark result or metric is
claimed here.

## Frozen corrections

The freeze removes exact benchmark-phrase ambiguity rules, preserves typed dish and
restaurant references, routes named restaurants through restaurant discovery, avoids
clearing unresolved fields indiscriminately, requires grounded conflict explanations,
and keeps raw and feasibility-aware judgments separate. Paraphrase and negative
evaluator regressions passed in the freeze CI.

## Required execution

The planned command, which was **not executed** because the isolated PostgreSQL
deployment was unavailable, is:

```powershell
.venv\Scripts\python.exe -m evals.run `
  --base-url http://127.0.0.1:8000 `
  --database-url $test `
  --all --browser `
  --output-dir artifacts/p6-b2-full-live-baseline `
  --model openai/gpt-oss-120b
```

The run must use live Groq `openai/gpt-oss-120b`, an isolated PostgreSQL database,
and all 40 original intent records exactly once. Development intents are IDs
`1, 3, 4, 5, 6, 11`; the remaining set is the other 34 IDs.

## Infrastructure evidence

Checks performed on 2026-12-24:

- No process was listening on ports 8000, 5432, or 55432.
- Docker CLI could not connect to either Docker Desktop named pipe; Docker Desktop
  is not installed/running on this workstation.
- The `postgresql-x64-17` Windows service is stopped and its configured
  `pg_ctl.exe` path (`C:\Program Files\PostgreSQL\17\bin\pg_ctl.exe`) does not
  exist.
- Consequently migrations, seeding, health/MCP verification, and the live runner
  were not attempted against a non-isolated database.

No Supabase connection was used and no destructive operation was performed.

## Required intervention

Provide a disposable PostgreSQL deployment (recommended: start Docker Desktop and
make the Docker engine available), then create the isolated `twiggy-p6b1-postgres`
database on port 55432, apply migrations and seed it. Once `127.0.0.1:55432` is
reachable, rerun the exact command above with the existing server-side Groq key and
`GENIE_PROVIDER=openai_compatible`, `GENIE_MODEL=openai/gpt-oss-120b`. The key must
remain in the environment and must not be printed or committed.

## Results and limitations

All-40 and remaining-34 live results: **not available (blocked)**. Token usage,
latency, cost, safety violations and failure classifications therefore have no
live values. Prior P6-B1/B1.1 evidence remains unchanged and is not substituted for
this requested run. No cases were silently retried, discarded or tuned during this
blocked attempt.

The branch remains unmerged and P6-C has not started.
