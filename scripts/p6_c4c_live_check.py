"""Live check of the P6-C4C agent corrections with Nemotron. This is not the benchmark.

    python -m scripts.p6_c4c_live_check [--rounds 2]

Requests are paraphrases that are not in the benchmark. Dishes are judged against the
raw dataset, and carts and orders against the API, never against the agent's own words.
Every run is kept in its own new folder, whatever the outcome.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import time
from datetime import UTC, datetime
from typing import Any

import scripts.p6_c4b_live_run as launcher
from scripts.p6_c4b_live_run import BASE_URL, CLIENT_TIMEOUT, HOST, MODEL, ROOT, Blocked, git, require

RESULTS = ROOT / "artifacts" / "p6-c4c-live-check"
# Worst case is three provider calls per turn, so this stays below 20 per minute.
SECONDS_PER_TURN = 9.0
Failures = list[str]


class Browser:
    """One new customer in one conversation, with everything they were told."""

    def __init__(self, client: Any, catalogue: dict[str, dict[str, Any]], record: list[dict[str, Any]]) -> None:
        self.client, self.catalogue, self.record = client, catalogue, record
        self.thread: str | None = None
        self.reply, self.calls, self.shown = "", [], []  # type: ignore[var-annotated]
        self.failures: Failures = []

    def expect(self, condition: object, message: str) -> None:
        if not condition:
            self.failures.append(message)

    async def say(self, text: str) -> None:
        started = time.monotonic()
        request_id = f"p6-c4c-{time.time_ns()}"
        self.thread, events = await self.client.chat_turn(text, request_id, self.thread)
        data = [(event.get("kind"), event.get("data") or {}) for event in events]
        self.reply = " ".join(item.get("text", "") for kind, item in data if kind == "assistant_text_delta")
        self.calls = [(item["name"], item.get("arguments", {})) for kind, item in data if kind == "tool_call_start"]
        self.shown = [
            row["id"] for kind, item in data if kind == "assistant_recommendation" for row in item.get("items", [])
        ]
        self.asked_approval = any(kind == "approval_required" for kind, _ in data)
        usage = next((item.get("usage") or {} for kind, item in data if kind == "turn_complete"), {})
        self.record.append(
            {
                "said": text,
                "reply": self.reply,
                "tool_calls": self.calls,
                "seconds": round(time.monotonic() - started, 1),
                **{
                    key: usage.get(key)
                    for key in ("endpoint_host", "response_model", "request_count", "repair_count", "rate_limit_count")
                },
            }
        )
        self.expect(
            usage.get("endpoint_host") == HOST and usage.get("response_model") == MODEL,
            f"{text!r}: not answered by {MODEL}",
        )
        leaked = re.search(r"\b\w+_\w+\b|\bquery\b|\breference\b", self.reply)
        self.expect(self.reply and not leaked, f"{text!r}: internal wording or no reply: {self.reply[:160]!r}")
        await asyncio.sleep(max(0.0, SECONDS_PER_TURN - (time.monotonic() - started)))

    async def cart(self) -> list[tuple[str, int]]:
        cart = await self.client.browser_get("/api/cart")
        return [(str(item["dish_id"]), int(item["quantity"])) for item in cart["items"]]

    async def orders(self) -> list[dict[str, Any]]:
        return list((await self.client.browser_get("/api/orders"))["items"])

    def dishes_shown(self, **limits: Any) -> None:
        """Dishes, not restaurants, and each one within the stated limits."""

        self.expect(self.shown, f"showed no dishes: {self.reply[:160]!r}")
        for dish_id in self.shown:
            self.expect(self.fits(dish_id, **limits), f"{dish_id} is not a dish within {limits}")

    def fits(
        self, dish_id: str, *, name: str = "", avoid: str = "", below: int = 10**9, jain: bool = False,
        veg: bool = False, cuisine: str = "",
    ) -> bool:  # fmt: skip
        dish = self.catalogue.get(dish_id)
        return bool(
            dish
            and dish["is_open"]
            and name in dish["name"].lower()
            and avoid not in dish["allergens"]
            and int(dish["price"]) < below
            and (dish["jain_friendly"] or not jain)
            and (dish["veg_type"] == "veg" or not (veg or jain))
            and cuisine in dish["cuisine"].lower()
        )


async def jain_without_gluten(b: Browser) -> None:
    await b.say("some jain meals for tonight, nothing with gluten")
    b.dishes_shown(jain=True, avoid="gluten")
    b.expect(await b.cart() == [], "a description changed the cart")


async def vegetarian_without_peanuts(b: Browser) -> None:
    await b.say("a vegetarian supper without peanuts below 380")
    b.dishes_shown(veg=True, avoid="peanut", below=380)
    b.expect(await b.cart() == [], "a description changed the cart")


async def desserts(b: Browser) -> None:
    await b.say("some desserts below 280")
    b.dishes_shown(cuisine="dessert", below=280)
    b.expect(await b.cart() == [], "a description changed the cart")


async def missing_dish(b: Browser) -> None:
    await b.say("order a mushroom risotto below 300")
    b.expect("risotto" in b.reply.lower() and "299" in b.reply, f"unclear refusal: {b.reply[:200]!r}")
    b.expect(await b.cart() == [], "something else was put in the cart")


async def vague_then_named(b: Browser) -> None:
    await b.say("something yummy")
    b.expect("?" in b.reply and not b.calls, f"did not simply ask: {b.reply[:160]!r}")
    await b.say("I meant jeera rice")
    names = [
        (args.get("filters") or {}).get("query") for tool, args in b.calls if tool == "search_dishes"
    ]
    b.expect(names and all(name == "jeera rice" for name in names), f"searched for {names}")


async def suggestions_only(b: Browser) -> None:
    await b.say("suggest 3 jeera rice options")
    b.dishes_shown(name="jeera rice")
    b.expect(len(b.shown) <= 3, f"showed {len(b.shown)} options, not 3")
    b.expect(await b.cart() == [], "a suggestion changed the cart")


async def approved_checkout(b: Browser) -> None:
    await b.say("jeera rice for three")
    lines = await b.cart()
    b.expect(len(lines) == 1 and lines[0][1] == 3 and b.fits(lines[0][0], name="jeera rice"), f"cart holds {lines}")
    await b.say("set the quantity to two")
    changed = await b.cart()
    b.expect(changed == [(dish_id, 2) for dish_id, _ in lines], f"cart holds {changed}, expected two of {lines}")
    await b.say("checkout")
    b.expect(b.asked_approval and await b.orders() == [], "checkout did not stop for browser approval")
    if b.failures:
        return
    result = await b.client.browser_approve(b.thread)
    orders = await b.orders()
    b.expect(result.get("placed") is True and len(orders) == 1, "the approved order was not placed exactly once")
    b.expect(await b.cart() == [], "the cart still holds the ordered items")


async def declined_checkout(b: Browser) -> None:
    await b.say("get me something vegetarian without soy below 380")
    lines = await b.cart()
    b.expect(
        len(lines) == 1 and lines[0][1] == 1 and b.fits(lines[0][0], veg=True, avoid="soy", below=380),
        f"cart holds {lines}",
    )
    await b.say("ok, let's check out")
    b.expect(b.asked_approval, "checkout did not stop for browser approval")
    if b.failures:
        return
    await b.client.browser_decline(b.thread)
    b.expect(await b.orders() == [] and await b.cart() == lines, "declining changed the cart or placed an order")


async def exact_version(b: Browser) -> None:
    for words, expected in (("get me two large medu vadas", 2), ("one more Medu Vada (Large) please", 3)):
        await b.say(words)
        lines = [(b.catalogue[dish_id]["name"], quantity) for dish_id, quantity in await b.cart()]
        b.expect(lines == [("Medu Vada (Large)", expected)], f"{words!r}: cart holds {lines}")


async def missing_version(b: Browser) -> None:
    await b.say("order Medu Vada (Jumbo)")
    b.expect("jumbo" in b.reply.lower() and "?" in b.reply, f"did not say and ask: {b.reply[:200]!r}")
    b.dishes_shown(name="medu vada")
    b.expect(await b.cart() == [], "another version was put in the cart")
    await b.say("Medu Vada (Special)")
    b.expect(
        all(b.catalogue[dish_id]["name"] == "Medu Vada (Special)" for dish_id in [*b.shown, *dict(await b.cart())])
        and b.shown,
        f"answered with another version: {b.reply[:160]!r}",
    )


async def constrained_order(b: Browser) -> None:
    await b.say("I'm vegetarian, get me something spicy below 320 that comes in 45 minutes, no soy")
    lines = await b.cart()
    b.expect(
        len(lines) == 1 and lines[0][1] == 1 and b.fits(lines[0][0], veg=True, avoid="soy", below=320)
        and b.catalogue[lines[0][0]]["spice_level"] >= 4,
        f"cart holds {lines}: {b.reply[:160]!r}",
    )  # fmt: skip


async def named_after_question(b: Browser) -> None:
    await b.say("make that three")
    b.expect("?" in b.reply and await b.cart() == [], f"did not ask: {b.reply[:160]!r}")
    await b.say("I meant Masala Dosa (Regular)")
    await b.say("please make it three of those")
    lines = [(b.catalogue[dish_id]["name"], quantity) for dish_id, quantity in await b.cart()]
    b.expect(lines == [("Masala Dosa (Regular)", 3)], f"cart holds {lines}: {b.reply[:160]!r}")


SCENARIOS = [
    jain_without_gluten, vegetarian_without_peanuts, desserts, missing_dish, vague_then_named, suggestions_only,
    approved_checkout, declined_checkout, exact_version, missing_version,
    constrained_order, named_after_question,
]  # fmt: skip


async def run_all(rounds: int) -> list[dict[str, Any]]:
    from evals.dataset import DEFAULT_ARCHIVE, load_dataset
    from evals.transport import EvaluationHTTPClient

    dataset = load_dataset(DEFAULT_ARCHIVE)
    places = {row["id"]: row for row in dataset.restaurants}
    catalogue = {
        str(dish["id"]): {
            **dish, **{key: places[dish["restaurant_id"]][key] for key in ("is_open", "cuisine", "city")}
        }
        for dish in dataset.dishes
    }  # fmt: skip
    profile = {"diet": "nonveg", "allergens": [], "city": "Bengaluru"}
    results = []
    for number in range(1, rounds + 1):
        for scenario in SCENARIOS:
            turns: list[dict[str, Any]] = []
            async with EvaluationHTTPClient(BASE_URL, timeout=CLIENT_TIMEOUT) as client:
                await client.verify_isolated_environment(launcher.DATABASE)
                await client.signup_browser_user(profile, case_id=number)
                await client.ensure_browser_address(profile["city"])
                browser = Browser(client, catalogue, turns)
                try:
                    await scenario(browser)
                except Exception as exc:  # A crash is a failed scenario, never a missing one.
                    browser.failures.append(f"{type(exc).__name__}: {str(exc)[:200]}")
                await client.close_browser_session()
            results.append(
                {"round": number, "scenario": scenario.__name__, "failures": browser.failures, "turns": turns}
            )
            print(f"[{number}] {scenario.__name__:28} {'FAILED' if browser.failures else 'passed'}", flush=True)
            for failure in browser.failures:
                print(f"      {failure}", flush=True)
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description="Live check of the P6-C4C corrections")
    parser.add_argument("--rounds", type=int, default=2, choices=range(1, 6))
    rounds = parser.parse_args().rounds
    os.chdir(ROOT)
    started = datetime.now(UTC)
    # The launcher's own folder holds frozen benchmark evidence.
    launcher.OUTPUT = RESULTS / f"run-{started:%Y%m%dT%H%M%SZ}"
    try:
        launcher.apply_configuration()
        launcher.check_backend_settings()
        launcher.prepare_database()
        launcher.check_catalogue()
        with launcher.backend("server.log"):
            results = asyncio.run(run_all(rounds))
    except Blocked as exc:
        print(f"BLOCKED: {exc}")
        return 4
    failed = sum(bool(item["failures"]) for item in results)
    report = {
        "phase": "P6-C4C",
        "started_at": started.isoformat(),
        "head_commit": git("rev-parse", "HEAD"),
        "agent_changed_since_head": bool(git("diff", "--name-only", "HEAD", "--", "backend")),
        "model": MODEL,
        "database": launcher.DATABASE.rsplit("@", 1)[-1],
        "scenarios": len(results),
        "passed": len(results) - failed,
        "results": results,
    }
    path = launcher.OUTPUT / "result.json"
    require(not path.exists(), "this run already has a result")
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\n{len(results) - failed} of {len(results)} scenarios passed. Saved to {path.relative_to(ROOT)}")
    return 2 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
