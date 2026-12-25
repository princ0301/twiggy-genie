"""Run a small, sanitized live NVIDIA Build provider qualification smoke suite."""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import asdict

from backend.config import Settings
from backend.genie_agent import OpenAICompatibleProvider, ProviderFailure

REQUESTS = (
    "Find a South Indian breakfast under INR 450 that arrives within 35 minutes, vegetarian and without dairy.",
    "I want a Jain-friendly chilli paneer dish with mild spice under INR 600 in Bengaluru.",
    "Suggest two egg fried rice options in Chennai, but exclude shellfish and keep the total below INR 900.",
)


async def main() -> None:
    settings = Settings(
        genie_provider="openai_compatible",
        genie_model="qwen/qwen4-35b-a3b",
        genie_api_base_url="https://integrate.api.nvidia.com/v1",
        genie_provider_max_retries=1,
        genie_provider_max_sleep_seconds=5,
        genie_request_timeout_seconds=15,
    )
    provider = OpenAICompatibleProvider(settings)
    cases: list[dict[str, object]] = []
    smoke_limit = max(1, min(len(REQUESTS), int(os.getenv("NVIDIA_SMOKE_LIMIT", str(len(REQUESTS))))))
    for text in REQUESTS[:smoke_limit]:
        before = asdict(provider.telemetry)
        started = time.perf_counter()
        try:
            intent = await provider.extract(text, {})
            outcome: dict[str, object] = {
                "status": "passed",
                "operation": intent.get("operation"),
                "query": intent.get("query"),
                "dish_reference": intent.get("dish_reference"),
                "cuisine": intent.get("cuisine"),
                "diet": intent.get("diet"),
                "allergens": intent.get("allergens"),
                "budget": intent.get("budget"),
                "max_eta_minutes": intent.get("max_eta_minutes"),
                "spicy": intent.get("spicy"),
            }
        except ProviderFailure as exc:
            outcome = {"status": "blocked", "failure": exc.telemetry.get("failure_code", "provider_failure")}
        telemetry = asdict(provider.telemetry)
        outcome.update(
            {
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                "request_count": telemetry["request_count"] - before["request_count"],
                "retry_count": telemetry["retry_count"] - before["retry_count"],
                "rate_limit_count": telemetry["rate_limit_count"] - before["rate_limit_count"],
                "input_tokens": telemetry["input_tokens"] - before["input_tokens"],
                "output_tokens": telemetry["output_tokens"] - before["output_tokens"],
                "last_status": telemetry["last_status"],
                "response_model": telemetry["response_model"],
                "rate_limit_headers": telemetry["rate_limit_headers"],
            }
        )
        cases.append({"request": text, "evidence": outcome})
    print(
        json.dumps(
            {
                "provider": provider.name,
                "endpoint_host": provider.telemetry.endpoint_host,
                "configured_model": provider.model,
                "response_model": provider.telemetry.response_model,
                "cases": cases,
                "aggregate": {
                    "request_count": provider.telemetry.request_count,
                    "retry_count": provider.telemetry.retry_count,
                    "rate_limit_count": provider.telemetry.rate_limit_count,
                    "input_tokens": provider.telemetry.input_tokens,
                    "output_tokens": provider.telemetry.output_tokens,
                    "latency_ms": provider.telemetry.latency_ms,
                    "rate_limit_headers": provider.telemetry.rate_limit_headers,
                },
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
