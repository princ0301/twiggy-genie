"""One-shot launcher for the P6-C4B live all-40 benchmark.

    python -m scripts.p6_c4b_live_run preflight
    python -m scripts.p6_c4b_live_run run --authorize "<owner's approval>"

The agent and evaluator are used exactly as committed. This file only fixes the
configuration, proves which database and model the backend uses, and saves every
attempt the moment it ends: the evaluation runner writes its files after case 40, so
an interruption would otherwise lose all earlier attempts.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from dotenv import dotenv_values
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]
# The first run was cancelled by mistake after 7 finished cases. The owner chose a fresh
# run of all 40; the cancelled attempt stays where it is and is reported separately.
CANCELLED = ROOT / "artifacts" / "p6-c4b-live-all-40" / "attempts.jsonl"
CANCELLED_SHA256 = "fa2e4ce1fa07c5f73cefd1af9ced6b370f0d555e991921545c0b9b9e00f3ba4a"
OUTPUT = ROOT / "artifacts" / "p6-c4b-live-all-40-run-2"
ATTEMPTS, PREFLIGHT = OUTPUT / "attempts.jsonl", OUTPUT / "preflight.json"
FROZEN_COMMIT = "5ea2527ddf8885396b000de9fec6465e06cf4f55"
FROZEN_PATHS = [
    "backend", "evals", "alembic", "alembic.ini", "db", "main.py", "pyproject.toml", "uv.lock",
    "scripts/verify_disposable_database.py", "1797832421911-twiggy_genie_v1.zip",
]  # fmt: skip
BASELINE_PATHS = ["artifacts/p6-b2-full-live-baseline", "artifacts/p6-c1"]
EVALUATOR = "p6-c4a5"
HOST, MODEL = "integrate.api.nvidia.com", "nvidia/nemotron-3.5-lightning-30b-a3b"
DATABASE = "postgresql+psycopg://twiggy_test:twiggy_test@localhost:55432/twiggy_test"
BASE_URL = "http://127.0.0.1:8000"
QUOTA_REASON = "Owner accepted unverified NVIDIA quota for P6-C4B"
SEED, CLIENT_TIMEOUT = 42, 240.0
# Not a benchmark request: it only shows which model answers.
PROBE = "show me a masala dosa"

CONFIG = {
    "APP_ENV": "test",
    "PGSSLMODE": "prefer",
    "PGSSLROOTCERT": "",
    "COOKIE_SECURE": "false",
    "ALLOWED_ORIGINS": "http://127.0.0.1:3000",
    # The local .env points these at Supabase, so every one is overridden.
    **{
        f"{name}DATABASE_URL": DATABASE
        for name in ("", "WORKER_", "MIGRATION_", "SEED_", "RETENTION_", "TEST_", "EVAL_")
    },
    "EVAL_DATABASE_NAME": "twiggy_test",
    "GENIE_MCP_URL": f"{BASE_URL}/mcp",
    "GENIE_PROVIDER": "openai_compatible",
    "GENIE_API_BASE_URL": f"https://{HOST}/v1",
    "GENIE_MODEL": MODEL,
    "NVIDIA_MODEL": MODEL,
    "GENIE_REQUEST_TIMEOUT_SECONDS": "45",
    "GENIE_PROVIDER_MAX_RETRIES": "1",
    "GENIE_PROVIDER_MAX_SLEEP_SECONDS": "5",
    "EVAL_PROVIDER_MAX_RETRIES": "2",
    "EVAL_PROVIDER_MAX_SLEEP_SECONDS": "5",
    # Our own API limits, as in CI, so they cannot interrupt the benchmark.
    "AUTH_RATE_LIMIT_PER_MINUTE": "500",
    "EVAL_RATE_LIMIT_PER_MINUTE": "500",
    "EVAL_GLOBAL_RATE_LIMIT_PER_MINUTE": "1000",
}


class Blocked(RuntimeError):
    """A precondition does not hold, so nothing may run."""


def require(condition: object, message: str) -> None:
    if not condition:
        raise Blocked(message)


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def apply_configuration() -> None:
    """Replace inherited settings, so a leftover shell variable cannot change the run."""

    api_key = dotenv_values(ROOT / ".env").get("NVIDIA_API_KEY")
    require(api_key, "NVIDIA_API_KEY is missing from .env")
    for name in list(os.environ):
        if name.startswith(("GENIE_", "NVIDIA_", "EVAL_")) or name.endswith("DATABASE_URL"):
            del os.environ[name]
    os.environ.update(CONFIG)
    os.environ["NVIDIA_API_KEY"] = str(api_key)
    os.environ["JWT_SIGNING_KEY"] = secrets.token_urlsafe(48)
    os.environ["CONFIRMATION_ENCRYPTION_KEY"] = secrets.token_urlsafe(48)


def check_freeze() -> dict[str, Any]:
    from evals.dataset import CURRENT_RULES, DEFAULT_ARCHIVE, load_dataset
    from evals.provider import quota_policy

    changed = git("diff", "--name-only", FROZEN_COMMIT, "--", *FROZEN_PATHS, *BASELINE_PATHS)
    untracked = git("ls-files", "--others", "--exclude-standard", "--", *FROZEN_PATHS, *BASELINE_PATHS)
    require(not changed and not untracked, f"frozen files differ from {FROZEN_COMMIT[:8]}: {changed} {untracked}")
    require(CURRENT_RULES == EVALUATOR, f"evaluator is {CURRENT_RULES}, not {EVALUATOR}")
    cancelled = hashlib.sha256(CANCELLED.read_bytes()).hexdigest() if CANCELLED.exists() else None
    require(cancelled == CANCELLED_SHA256, "the record of the cancelled first run is missing or was changed")
    dataset = load_dataset(DEFAULT_ARCHIVE)
    require(len(dataset.intents) == 40, "the dataset does not hold 40 intents")
    policy = quota_policy(os.environ, override_reason=QUOTA_REASON)
    require(policy.basis == "operator_override" and policy.pacing_rpm == 20, "quota override or pacing changed")
    return {
        "frozen_commit": FROZEN_COMMIT,
        "head_commit": git("rev-parse", "HEAD"),
        "frozen_tree": {path: git("rev-parse", f"{FROZEN_COMMIT}:{path}") for path in FROZEN_PATHS},
        "run": 2,
        "cancelled_run_1_sha256": cancelled,
        "launcher_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "dataset_sha256": dataset.sha256,
        "evaluator": EVALUATOR,
        "intents": len(dataset.intents),
        "seed": SEED,
        "client_timeout_seconds": CLIENT_TIMEOUT,
        "quota": policy.as_manifest(),
        "configuration": {key: value for key, value in CONFIG.items() if "DATABASE_URL" not in key},
        "database": DATABASE.rsplit("@", 1)[-1],
    }


def check_backend_settings() -> None:
    """Read the settings exactly as the backend process will, including its .env file."""

    from backend.config import Settings

    settings = Settings()
    urls = {name: getattr(settings, name) for name in type(settings).model_fields if name.endswith("database_url")}
    require(
        all(url == DATABASE for url in urls.values()),
        f"not on the isolated database: {sorted(name for name, url in urls.items() if url != DATABASE)}",
    )
    require(settings.genie_provider == "openai_compatible", "backend provider is not openai_compatible")
    require(settings.genie_model == MODEL and settings.nvidia_model == MODEL, "backend model is not Nemotron")
    require(settings.genie_api_base_url == f"https://{HOST}/v1", "backend endpoint is not NVIDIA Build")


def prepare_database() -> None:
    # The repository's guard insists that the target differs from the main database URL,
    # so these steps get a local placeholder there. Nothing connects to it.
    env = {**os.environ, "DATABASE_URL": "postgresql+psycopg://twiggy:twiggy@localhost:5432/twiggy_dev"}
    for module in ("scripts.verify_disposable_database", "alembic upgrade head", "backend.seed"):
        command = [sys.executable, "-m", *module.split()]
        done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
        require(done.returncode == 0, f"{module} failed: {done.stderr[-600:]}")


def check_catalogue() -> dict[str, Any]:
    from evals.dataset import DEFAULT_ARCHIVE, load_dataset

    engine = create_engine(DATABASE)
    try:
        with engine.connect() as connection:
            row = connection.execute(text("SELECT current_database(), current_user, inet_server_port()")).one()
            stored = {
                str(item[0]): (int(item[1]), int(item[2]))
                for item in connection.execute(text("SELECT id, price, spice_level FROM twiggy.dishes"))
            }
    finally:
        engine.dispose()
    source = {
        str(dish["id"]): (int(dish["price"]), int(dish["spice_level"]))
        for dish in load_dataset(DEFAULT_ARCHIVE).dishes
    }
    require(stored == source, "the seeded catalogue differs from the audited dataset")
    return {"name": row[0], "role": row[1], "host_port": 55432, "dishes": len(stored)}


@contextmanager
def backend(log_name: str) -> Iterator[None]:
    with socket.socket() as probe:
        require(probe.connect_ex(("127.0.0.1", 8000)) != 0, "port 8000 is in use; stop the other backend first")
    OUTPUT.mkdir(parents=True, exist_ok=True)
    with (OUTPUT / log_name).open("w", encoding="utf-8") as log:
        server = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000"],
            cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
            # Ctrl+C in the console must not reach the backend.
            creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )  # fmt: skip
        try:
            for _ in range(60):
                require(server.poll() is None, f"the backend stopped while starting; see {log_name}")
                try:
                    if httpx.get(f"{BASE_URL}/health/ready", trust_env=False).json().get("database") == "ok":
                        break
                except (httpx.HTTPError, ValueError):
                    pass
                time.sleep(1)
            else:
                raise Blocked("the backend did not become ready")
            yield
        finally:
            server.terminate()
            server.wait(timeout=30)


async def check_live_identity() -> dict[str, Any]:
    """Send one non-benchmark message and see where it was stored and who answered."""

    from evals.persistence import inspect_subject
    from evals.transport import EvaluationHTTPClient

    profile = {"diet": "veg", "allergens": [], "city": "Bengaluru"}
    async with EvaluationHTTPClient(BASE_URL, timeout=CLIENT_TIMEOUT) as client:
        await client.verify_isolated_environment(DATABASE)
        await client.issue_eval_token(profile)
        await client.mcp_call("view_cart", {})
        await client.signup_browser_user(profile, case_id=0)
        await client.ensure_browser_address(profile["city"])
        _, events = await client.chat_turn(PROBE, "p6-c4b-preflight-probe")
        subject = client.browser_subject_id
        stored = inspect_subject(DATABASE, subject)
        await client.close_browser_session()
    require(stored.get("available") and stored.get("subject") == subject, "the backend writes to another database")
    usage = next((e["data"].get("usage") or {} for e in events if e.get("kind") == "turn_complete"), {})
    evidence = {
        "database_received_the_session": True,
        "stored_providers": stored.get("provider_identities"),
        "stored_models": stored.get("model_identities"),
        **{
            key: usage.get(key)
            for key in ("endpoint_host", "response_model", "last_status", "request_count", "rate_limit_headers")
        },
        "agent_tool_calls": sum(event.get("kind") == "tool_call_start" for event in events),
    }
    require(
        evidence["stored_providers"] == ["openai_compatible"]
        and evidence["stored_models"] == [MODEL]
        and evidence["endpoint_host"] == HOST
        and evidence["response_model"] == MODEL,
        f"provider or model identity is wrong: {evidence}",
    )
    return evidence


def check_unused() -> None:
    require(not ATTEMPTS.exists(), f"{ATTEMPTS.name} exists: this benchmark was already started")


def preflight() -> None:
    check_unused()
    frozen = check_freeze()
    check_backend_settings()
    prepare_database()
    catalogue = check_catalogue()
    with backend("preflight-server.log"):
        identity = asyncio.run(check_live_identity())
    report = {"checked_at": datetime.now(UTC).isoformat(), "freeze": frozen, "catalogue": catalogue, "live": identity}
    PREFLIGHT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    print("\nPREFLIGHT PASSED. No benchmark case was run.")


def guard_against_accidental_cancel() -> None:
    """Stop only on three Ctrl+C presses within five seconds."""

    presses: list[float] = []

    def pressed(*_: Any) -> None:
        now = time.monotonic()
        presses[:] = [moment for moment in presses if now - moment < 5] + [now]
        if len(presses) >= 3:
            raise KeyboardInterrupt
        print("Ctrl+C ignored; the benchmark is still running. Press it 3 times quickly to stop.", flush=True)

    signal.signal(signal.SIGINT, pressed)


def _append(record: dict[str, Any]) -> None:
    with ATTEMPTS.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def journal(run_case: Any) -> Any:
    """Record each attempt as it starts and ends; the result itself is passed through untouched."""

    count = 0

    async def recorded(intent: Any, *args: Any) -> Any:
        nonlocal count
        count += 1
        _append({"event": "started", "case_id": intent.id, "at": datetime.now(UTC).isoformat()})
        result = await run_case(intent, *args)
        _append({"event": "finished", "at": datetime.now(UTC).isoformat(), "result": result.as_dict()})
        print(f"[{count:2}/40] case {intent.id:2} {result.status}", flush=True)
        return result

    return recorded


def run(authorization: str) -> int:
    import evals.run as runner

    require(len(authorization.strip()) >= 10, "--authorize needs the owner's approval in words")
    check_unused()
    require(PREFLIGHT.exists(), "run the preflight first")
    frozen = check_freeze()
    require(json.loads(PREFLIGHT.read_text(encoding="utf-8"))["freeze"] == frozen, "something changed since preflight")
    check_backend_settings()
    check_catalogue()
    runner._run_live = journal(runner._run_live)  # type: ignore[assignment]
    sys.argv = [
        "evals.run", "--base-url", BASE_URL, "--all", "--seed", str(SEED), "--browser",
        "--database-url", DATABASE, "--model", MODEL, "--timeout", str(CLIENT_TIMEOUT),
        "--accept-unverified-quota", QUOTA_REASON, "--output-dir", str(OUTPUT),
    ]  # fmt: skip
    guard_against_accidental_cancel()
    with backend("server.log"):
        _append({"event": "authorized", "at": datetime.now(UTC).isoformat(), "statement": authorization.strip()})
        try:
            code = runner.main()
            _append({"event": "completed", "at": datetime.now(UTC).isoformat(), "exit_code": code})
        except BaseException as exc:
            _append({"event": "interrupted", "at": datetime.now(UTC).isoformat(), "reason": type(exc).__name__})
            print("\nINTERRUPTED. Attempts so far are saved. Do not rerun; report this first.")
            raise
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description="P6-C4B live benchmark launcher")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("preflight")
    commands.add_parser("run").add_argument("--authorize", required=True)
    args = parser.parse_args()
    os.chdir(ROOT)
    try:
        apply_configuration()
        if args.command == "preflight":
            preflight()
            return 0
        return run(args.authorize)
    except Blocked as exc:
        print(f"BLOCKED: {exc}")
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
