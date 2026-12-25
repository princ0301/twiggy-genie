"""Run a small, sanitized live NVIDIA Build provider qualification smoke suite."""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import asdict

import httpx

from backend.config import Settings
from backend.genie_agent import OpenAICompatibleProvider, ProviderFailure

REQUESTS = (
    "Find a South Indian breakfast under INR 450 that arrives within 35 minutes, vegetarian and without dairy.",
    "I want a Jain-friendly chilli paneer dish with mild spice under INR 600 in Bengaluru.",
    "Suggest two egg fried rice options in Chennai, but exclude shellfish and keep the total below INR 900.",
)


def _safe_headers(headers: httpx.Headers) -> dict[str, str]:
    names = (
        "retry-after",
        "x-ratelimit-limit-requests",
        "x-ratelimit-remaining-requests",
        "x-ratelimit-reset-requests",
        "x-ratelimit-limit-tokens",
        "x-ratelimit-remaining-tokens",
        "x-ratelimit-reset-tokens",
    )
    return {name: headers[name] for name in names if headers.get(name) is not None}


async def _original_streaming_probe(settings: Settings, timeout_seconds: float) -> dict[str, object]:
    """Probe NVIDIA's documented streaming shape without exposing response text."""

    started = time.perf_counter()
    payload = {
        "model": settings.genie_model,
        "messages": [{"role": "user", "content": "Return JSON with one key, ok, set to true."}],
        "temperature": 0,
        "top_p": 1,
        "max_tokens": 64,
        "stream": True,
        "chat_template_kwargs": {"enable_thinking": True},
    }
    result: dict[str, object] = {
        "payload_shape": "original_streaming",
        "status": "blocked",
        "first_chunk_ms": None,
        "chunks": 0,
        "rate_limit_headers": {},
    }
    if settings.nvidia_api_key is None:
        result["failure"] = "NVIDIA_API_KEY_NOT_CONFIGURED"
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        return result
    try:
        timeout = httpx.Timeout(timeout_seconds)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            async with client.stream(
                "POST",
                f"{settings.genie_api_base_url.rstrip('/')}/chat/completions",
                headers={
                    "Authorization": f"Bearer {settings.nvidia_api_key.get_secret_value()}",
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                },
                json=payload,
            ) as response:
                result["http_status"] = response.status_code
                result["rate_limit_headers"] = _safe_headers(response.headers)
                async for _chunk in response.aiter_bytes():
                    result["chunks"] = int(result["chunks"]) + 1
                    if result["first_chunk_ms"] is None:
                        result["first_chunk_ms"] = round((time.perf_counter() - started) * 1000, 2)
                result["status"] = "passed" if response.is_success else "blocked"
    except (httpx.HTTPError, httpx.TimeoutException) as exc:
        result["failure"] = type(exc).__name__
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
    return result


def _semantic_check(index: int, intent: dict[str, object]) -> tuple[bool, list[str]]:
    failures: list[str] = []
    budget = intent.get("budget")
    if index == 0:
        if intent.get("diet") != "veg":
            failures.append("diet_not_veg")
        if "dairy" not in {str(item).casefold() for item in intent.get("allergens", []) or []}:
            failures.append("dairy_exclusion_missing")
        if budget != 450:
            failures.append("budget_not_450")
        if intent.get("max_eta_minutes") != 35:
            failures.append("eta_not_35")
    elif index == 1:
        if intent.get("diet") != "jain":
            failures.append("diet_not_jain")
        if budget != 600:
            failures.append("budget_not_600")
        if intent.get("max_spice") is None and not intent.get("less_spicy"):
            failures.append("mild_spice_missing")
        if "chilli paneer" not in str(intent.get("dish_reference") or intent.get("query") or "").casefold():
            failures.append("dish_reference_missing")
    else:
        if intent.get("quantity") != 2:
            failures.append("quantity_not_2")
        if budget != 900:
            failures.append("budget_not_900")
        if "shellfish" not in {str(item).casefold() for item in intent.get("allergens", []) or []}:
            failures.append("shellfish_exclusion_missing")
        if "egg fried rice" not in str(intent.get("dish_reference") or intent.get("query") or "").casefold():
            failures.append("dish_reference_missing")
    return not failures, failures


async def main() -> None:
    timeout_seconds = max(1.0, min(60.0, float(os.getenv("NVIDIA_DIAGNOSTIC_TIMEOUT_SECONDS", "60"))))
    settings = Settings(
        genie_provider="openai_compatible",
        genie_model="qwen/qwen4-35b-a3b",
        genie_api_base_url="https://integrate.api.nvidia.com/v1",
        genie_provider_max_retries=0,
        genie_provider_max_sleep_seconds=5,
        genie_request_timeout_seconds=timeout_seconds,
    )
    stream_probe = await _original_streaming_probe(settings, timeout_seconds)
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
            semantic_pass, semantic_failures = _semantic_check(len(cases), intent)
            outcome["semantic_pass"] = semantic_pass
            outcome["semantic_failures"] = semantic_failures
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
                "endpoint_host": telemetry["endpoint_host"],
            }
        )
        cases.append({"request": text, "evidence": outcome})
    print(
        json.dumps(
            {
                "provider": provider.name,
                "endpoint_host": provider.telemetry.endpoint_host,
                "configured_model": provider.model,
                "diagnostic_timeout_seconds": timeout_seconds,
                "stream_probe": stream_probe,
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
