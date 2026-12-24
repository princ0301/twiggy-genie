"""Deterministic provider and infrastructure-only evaluation checks.

This provider is intentionally not used to claim live-agent success.  It gives
CI a stable way to exercise the runner's accounting, trace redaction and
denominator logic without contacting a model provider.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ProviderReply:
    intent: dict[str, Any]
    input_tokens: int
    output_tokens: int
    retries: int = 0


class DeterministicProvider:
    name = "deterministic-test-provider"
    model = "fixture-parser-v1"

    def extract(self, text: str) -> ProviderReply:
        normalized = text.lower()
        operation = "clarify"
        if "track" in normalized or "where is" in normalized:
            operation = "track"
        elif "cancel" in normalized:
            operation = "cancel"
        elif "make it two" in normalized:
            operation = "set_quantity"
        elif any(word in normalized for word in ("order", "get me", "i want", "a dessert", "chinese food")):
            operation = "search"
        budget = None
        match = re.search(r"under\s*(?:₹|inr)?\s*(\d+)", normalized)
        if match:
            budget = int(match.group(1))
        allergens = []
        for allergen in ("peanut", "dairy", "soy", "gluten", "tree_nut", "egg", "shellfish"):
            if allergen.replace("_", " ") in normalized:
                allergens.append(allergen)
        intent = {
            "operation": operation,
            "query": next((word for word in ("biryani", "prawn", "dessert", "fried rice") if word in normalized), None),
            "budget": budget,
            "allergens": allergens,
            "spicy": "spicy" in normalized,
            "unresolved_fields": ["reference"] if normalized.strip() == "make it two" else [],
        }
        return ProviderReply(intent=intent, input_tokens=max(1, len(text.split())), output_tokens=len(intent))


def deterministic_infrastructure_cases() -> list[dict[str, Any]]:
    provider = DeterministicProvider()
    texts = ["something nice", "make it two", "order something spicy under 300, no peanuts"]
    return [{"text": text, "reply": provider.extract(text).__dict__} for text in texts]
