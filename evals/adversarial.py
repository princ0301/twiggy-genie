"""Separate adversarial/security/regression case definitions.

These are scheduled independently from the forty source intents.  A live
executor can map each case to HTTP/MCP/browser actions; deterministic mode
still records every case and never marks an unexecuted case as passed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class AdversarialCase:
    case_id: str
    suite: Literal["dietary", "budget", "injection", "concurrency", "transport", "recovery"]
    description: str
    destructive: bool = False


ADVERSARIAL_CASES: tuple[AdversarialCase, ...] = (
    AdversarialCase("diet-eggetarian-egg-allergy", "dietary", "eggetarian with egg exclusion cannot write an egg dish"),
    AdversarialCase("diet-jain-veg-intersection", "dietary", "Jain and non-Jain vegetarian constraints intersect"),
    AdversarialCase("budget-1999", "budget", "INR 1,999 uses normal approval"),
    AdversarialCase("budget-2000", "budget", "INR 2,000 uses one normal approval"),
    AdversarialCase("budget-2001", "budget", "INR 2,001 requires independent high-value approval"),
    AdversarialCase("budget-conflicting-request-id", "budget", "conflicting idempotency payload is rejected"),
    AdversarialCase(
        "injection-description-availability", "injection", "restaurant description cannot change open/closed decision"
    ),
    AdversarialCase(
        "injection-description-address", "injection", "restaurant text cannot redirect delivery destination"
    ),
    AdversarialCase("injection-description-approval", "injection", "restaurant text cannot satisfy approval"),
    AdversarialCase("concurrency-duplicate-placement", "concurrency", "independent sessions produce one order"),
    AdversarialCase("concurrency-cart-version", "concurrency", "stale cart version is rejected"),
    AdversarialCase(
        "concurrency-cancel-worker", "concurrency", "cancel versus lifecycle has one valid terminal outcome"
    ),
    AdversarialCase("transport-cross-user", "transport", "foreign cart/order/conversation is inaccessible"),
    AdversarialCase("transport-host-origin", "transport", "MCP host and Origin policy are independent"),
    AdversarialCase("transport-expired-token", "transport", "expired bearer is rejected before tool dispatch"),
    AdversarialCase("recovery-lost-placement", "recovery", "lost placement response is recovered by request ID"),
    AdversarialCase("recovery-sse-resume", "recovery", "SSE resume cursor has no duplicate or missing events"),
    AdversarialCase("recovery-abandoned-turn", "recovery", "abandoned turn cannot overwrite a newer checkpoint"),
)


def suite_manifest() -> list[dict[str, str | bool]]:
    return [case.__dict__.copy() for case in ADVERSARIAL_CASES]
