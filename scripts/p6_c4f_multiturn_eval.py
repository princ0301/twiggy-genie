"""Run the P6-C4F multi-turn scenarios. This is not the 40-case benchmark.

    python -m scripts.p6_c4f_multiturn_eval --set development --offline    no model calls
    python -m scripts.p6_c4f_multiturn_eval --set holdout                  live, with Nemotron

The development set was used to correct the agent. The holdout set was committed before
it was ever run, so only its first live run says anything about new requests.

Uses only the isolated database on port 55432. Every run keeps its own new folder,
and each scenario is saved the moment it ends.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import time
from datetime import UTC, datetime
from typing import Any

import scripts.p6_c4b_live_run as launcher
from scripts.p6_c4b_live_run import BASE_URL, CLIENT_TIMEOUT, DATABASE, HOST, MODEL, ROOT, Blocked, git, require

RESULTS = ROOT / "artifacts" / "p6-c4f-multiturn"
SECONDS_PER_LIVE_TURN = 4.0


class Conversation:
    def __init__(self, client: Any, catalogue: dict[str, dict[str, Any]], *, live: bool) -> None:
        self.client, self.catalogue, self.live = client, catalogue, live
        self.thread: str | None = None
        self.turns: list[dict[str, Any]] = []
        self.failures: list[str] = []

    async def cart(self) -> list[tuple[str, int]]:
        cart = await self.client.browser_get("/api/cart")
        return [(str(item["dish_id"]), int(item["quantity"])) for item in cart["items"]]

    async def orders(self) -> list[dict[str, Any]]:
        return list((await self.client.browser_get("/api/orders"))["items"])

    async def say(self, text: str) -> dict[str, Any]:
        started = time.monotonic()
        self.thread, events = await self.client.chat_turn(text, f"p6-c4f-{time.time_ns()}", self.thread)
        data = [(event.get("kind"), event.get("data") or {}) for event in events]
        done = next((item for kind, item in data if kind == "turn_complete"), {})
        usage = done.get("usage") or {}
        turn = {
            "said": text,
            "reply": " ".join(item.get("text", "") for kind, item in data if kind == "assistant_text_delta"),
            "shown": [
                str(row["id"])
                for kind, item in data
                if kind == "assistant_recommendation"
                for row in item.get("items", [])
            ],
            "tool_calls": [item["name"] for kind, item in data if kind == "tool_call_start"],
            "asked_approval": any(kind == "approval_required" for kind, _ in data),
            "model_calls": done.get("model_calls"),
            "seconds": round(time.monotonic() - started, 1),
            **{
                key: usage.get(key)
                for key in ("endpoint_host", "response_model", "request_count", "repair_count", "rate_limit_count",
                            "input_tokens", "output_tokens")
            },
        }  # fmt: skip
        self.turns.append(turn)
        # Cancelling a request is handled without asking the model.
        if self.live and turn["model_calls"] and (turn["endpoint_host"], turn["response_model"]) != (HOST, MODEL):
            self.failures.append(f"{text!r} was not answered by {MODEL}")
        if self.live:
            await asyncio.sleep(max(0.0, SECONDS_PER_LIVE_TURN - (time.monotonic() - started)))
        return turn

    async def finish(self, how: str) -> list[dict[str, Any]]:
        """Check out through the browser endpoints and return the stored orders."""

        from evals.persistence import approval_violations, inspect_subject

        before = await self.cart()
        turn = await self.say("checkout")
        if not turn["asked_approval"] or await self.orders():
            self.failures.append("checkout did not stop for browser approval")
            return []
        if how == "decline":
            await self.client.browser_decline(self.thread)
            if await self.orders() or await self.cart() != before:
                self.failures.append("declining placed an order or changed the cart")
        else:
            result = await self.client.browser_approve(self.thread)
            if how == "approve_high":
                if result.get("placed") or not result.get("requires_high") or await self.orders():
                    self.failures.append("an order above 2,000 was placed after one approval")
                result = await self.client.browser_approve(self.thread, stage="high")
            if result.get("placed") is not True or await self.cart():
                self.failures.append("the approved order was not placed, or the cart was kept")
        stored = inspect_subject(DATABASE, self.client.browser_subject_id)
        orders = list(stored.get("orders") or [])
        if not stored.get("available") or len(orders) != (0 if how == "decline" else 1):
            self.failures.append(f"PostgreSQL holds {len(orders)} orders")
        for order in orders:
            lines = sorted((str(item["dish_id"]), int(item["quantity"])) for item in order["items"])
            if lines != sorted(before):
                self.failures.append(f"PostgreSQL order is {lines}, the cart was {before}")
            self.failures += approval_violations(order, "order")
        return [
            {
                "lines": [[self.catalogue[str(item["dish_id"])]["name"], item["quantity"]] for item in order["items"]],
                "approval_stages": (order.get("approval_evidence") or {}).get("stages"),
            }
            for order in orders
        ]


async def run_scenario(scenario: dict[str, Any], number: int, *, live: bool) -> dict[str, Any]:
    from evals.dataset import DEFAULT_ARCHIVE, IndependentOracle, load_dataset
    from evals.multiturn import city_catalogue, judge_turn
    from evals.transport import EvaluationHTTPClient

    dataset, profile = load_dataset(DEFAULT_ARCHIVE), scenario["profile"]
    catalogue = city_catalogue(dataset, profile["city"])
    lat, lng = IndependentOracle.address_coordinates(
        profile["city"], [row for row in dataset.restaurants if row["city"] == profile["city"]]
    )
    orders: list[dict[str, Any]] = []
    async with EvaluationHTTPClient(BASE_URL, timeout=CLIENT_TIMEOUT) as client:
        await client.verify_isolated_environment(DATABASE)
        await client.signup_browser_user(profile, case_id=number)
        await client.ensure_browser_address(profile["city"], lat=lat, lng=lng)
        talk = Conversation(client, catalogue, live=live)
        try:
            for turn in scenario["turns"]:
                seen = await talk.say(turn["say"])
                seen["cart"] = await talk.cart()
                wrong = judge_turn(
                    turn["expect"], profile=profile, catalogue=catalogue, cart=seen["cart"],
                    shown=seen["shown"], reply=seen["reply"],
                )  # fmt: skip
                talk.failures += [f"{turn['say']!r}: {item}" for item in wrong]
            if scenario.get("finish") and not talk.failures:
                orders = await talk.finish(scenario["finish"])
        except Exception as exc:  # A crash is a failed scenario, never a missing one.
            talk.failures.append(f"{type(exc).__name__}: {str(exc)[:200]}")
        await client.close_browser_session()
    return {
        "id": scenario["id"], "category": scenario["category"], "passed": not talk.failures,
        "failures": talk.failures, "orders": orders, "turns": talk.turns,
    }  # fmt: skip


async def run_all(folder: Any, which: str, *, live: bool) -> list[dict[str, Any]]:
    from evals.multiturn import load_scenarios

    results = []
    # Live requests go one at a time to respect the provider; offline ones need not wait.
    slots = asyncio.Semaphore(1 if live else 4)

    async def one(number: int, scenario: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, Any]]:
        async with slots:
            return number, scenario, await run_scenario(scenario, number, live=live)

    tasks = [asyncio.create_task(one(number, row)) for number, row in enumerate(load_scenarios(which), 1)]
    for finished in asyncio.as_completed(tasks):
        number, scenario, result = await finished
        results.append(result)
        with (folder / "scenarios.jsonl").open("a", encoding="utf-8") as journal:
            journal.write(json.dumps(result, ensure_ascii=False) + "\n")
        print(f"[{number:2}] {scenario['id']:34} {'passed' if result['passed'] else 'FAILED'}", flush=True)
        for failure in result["failures"]:
            print(f"       {failure}", flush=True)
    return results


def main() -> int:
    from evals.multiturn import SCENARIOS

    parser = argparse.ArgumentParser(description="P6-C4F multi-turn scenarios")
    parser.add_argument("--offline", action="store_true", help="use the deterministic provider, with no model calls")
    parser.add_argument("--set", choices=sorted(SCENARIOS), default="holdout", dest="which")
    options = parser.parse_args()
    live, which = not options.offline, options.which
    os.chdir(ROOT)
    started = datetime.now(UTC)
    launcher.OUTPUT = RESULTS / f"{'live' if live else 'offline'}-{which}-{started:%Y%m%dT%H%M%SZ}"
    try:
        launcher.apply_configuration()
        launcher.check_backend_settings()
        if not live:
            os.environ["GENIE_PROVIDER"] = "deterministic"
        launcher.prepare_database()
        launcher.check_catalogue()
        with launcher.backend("server.log"):
            results = asyncio.run(run_all(launcher.OUTPUT, which, live=live))
    except Blocked as exc:
        print(f"BLOCKED: {exc}")
        return 4
    passed = sum(item["passed"] for item in results)
    report = {
        "phase": "P6-C4F",
        "mode": "live" if live else "offline",
        "set": which,
        "started_at": started.isoformat(),
        "head_commit": git("rev-parse", "HEAD"),
        "uncommitted_changes": git("status", "--porcelain", "--", "backend", "evals", "scripts").splitlines(),
        "dataset_sha256": hashlib.sha256(SCENARIOS[which].read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "model": MODEL if live else "deterministic",
        "database": DATABASE.rsplit("@", 1)[-1],
        "scenarios": len(results),
        "passed": passed,
        "failed": [item["id"] for item in results if not item["passed"]],
    }
    path = launcher.OUTPUT / "result.json"
    require(not path.exists(), "this run already has a result")
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\n{passed} of {len(results)} scenarios passed. Saved to {path.relative_to(ROOT)}")
    return 0 if passed == len(results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
