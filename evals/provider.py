"""Provider quota, retry and HTTP classification helpers for evaluation runs.

These helpers are deliberately independent from commerce policy.  They make a
provider outage observable and bounded; they never turn an exhausted provider
into a successful evaluation.
"""

from __future__ import annotations

import asyncio
import email.utils
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC
from typing import Any, TypeVar
from urllib.parse import urlsplit

T = TypeVar("T")


class ProviderExhausted(RuntimeError):
    """The provider quota or bounded retry budget is exhausted."""

    def __init__(self, message: str, *, status_code: int | None = None, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


def _header(headers: Mapping[str, str], name: str) -> str | None:
    lowered = name.lower()
    for key, value in headers.items():
        if key.lower() == lowered:
            return str(value)
    return None


def reset_seconds(headers: Mapping[str, str], *, now: float | None = None) -> float | None:
    """Read Retry-After or provider reset headers as a non-negative delay."""

    current = time.time() if now is None else now
    retry_after = _header(headers, "retry-after")
    if retry_after:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            try:
                when = email.utils.parsedate_to_datetime(retry_after)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=UTC)
                return max(0.0, when.timestamp() - current)
            except (TypeError, ValueError, OverflowError):
                pass
    for name in (
        "x-ratelimit-reset-requests",
        "x-ratelimit-reset-tokens",
        "x-ratelimit-reset",
    ):
        value = _header(headers, name)
        if not value:
            continue
        try:
            numeric = float(value)
        except ValueError:
            continue
        # Providers vary between epoch seconds and a relative delay.
        return max(0.0, numeric - current) if numeric > current + 5 else max(0.0, numeric)
    return None


def classify_http(status_code: int, headers: Mapping[str, str] | None = None) -> str | None:
    if status_code == 429:
        return "provider_rate_limited"
    if status_code in {408, 425} or status_code >= 500:
        return "provider_transient"
    return None


@dataclass
class ProviderQuota:
    """Bounded request/token budget with provider reset observability."""

    daily_request_limit: int | None = None
    daily_token_limit: int | None = None
    requests_used: int = 0
    tokens_used: int = 0
    reset_at: float | None = None
    window_started: float = field(default_factory=time.time)
    requests_per_minute: int | None = None
    # Turns whose token usage the provider did not (fully) report.
    unknown_usage_count: int = 0
    recent_requests: list[tuple[float, int]] = field(default_factory=list)

    def pacing_delay(self, *, burst: int = 1, now: float | None = None) -> float:
        """Seconds to wait so ``burst`` more requests stay inside the declared RPM."""

        if self.requests_per_minute is None:
            return 0.0
        current = time.time() if now is None else now
        self.recent_requests = [row for row in self.recent_requests if current - row[0] < 60]
        budget = self.requests_per_minute - min(burst, self.requests_per_minute)
        used = sum(count for _, count in self.recent_requests)
        for sent_at, count in self.recent_requests:
            if used <= budget:
                return 0.0
            used -= count
            if used <= budget:
                return max(0.0, 60 - (current - sent_at))
        return 0.0

    def can_schedule(self, *, requests: int = 1, tokens: int = 0, now: float | None = None) -> bool:
        current = time.time() if now is None else now
        if current - self.window_started >= 86400:
            self.requests_used = 0
            self.tokens_used = 0
            self.window_started = current
        if self.reset_at is not None and current >= self.reset_at:
            self.reset_at = None
        if self.reset_at is not None and current < self.reset_at:
            return False
        if self.daily_request_limit is not None and self.requests_used + requests > self.daily_request_limit:
            return False
        if self.daily_token_limit is not None and self.tokens_used + tokens > self.daily_token_limit:
            return False
        return True

    def reserve(self, *, requests: int = 1, tokens: int = 0) -> None:
        if not self.can_schedule(requests=requests, tokens=tokens):
            raise ProviderExhausted("provider daily quota exhausted")
        self.requests_used += requests
        self.tokens_used += tokens
        self.recent_requests.append((time.time(), requests))

    def record_usage(self, *, input_tokens: int | None = 0, output_tokens: int | None = 0) -> None:
        """Count reported tokens; reasoning is already inside ``output_tokens``."""

        if input_tokens is None or output_tokens is None:
            self.unknown_usage_count += 1
        self.tokens_used += max(0, int(input_tokens or 0)) + max(0, int(output_tokens or 0))

    def reconcile_requests(self, actual_requests: int, *, reserved_requests: int = 1) -> None:
        """Replace a provisional chat reservation with provider request usage."""

        delta = max(0, int(actual_requests)) - max(0, int(reserved_requests))
        self.requests_used = max(0, self.requests_used + delta)
        if delta > 0:
            self.recent_requests.append((time.time(), delta))

    def observe_headers(self, headers: Mapping[str, str]) -> float | None:
        delay = reset_seconds(headers)
        if delay is not None:
            self.reset_at = time.time() + delay
        return delay


NVIDIA_BUILD_HOST = "integrate.api.nvidia.com"
# One chat turn can issue a request, one schema repair, and a bounded retry each.
WORST_CASE_REQUESTS_PER_TURN = 4


def live_provider_identity(env: Mapping[str, str]) -> tuple[str, str]:
    """Return the credential variable and model the backend will really use."""

    base_url = env.get("GENIE_API_BASE_URL", "")
    is_nvidia = (urlsplit(base_url).hostname or "").casefold() == NVIDIA_BUILD_HOST
    model = env.get("GENIE_MODEL") or "openai/gpt-oss-120b"
    if is_nvidia:
        return "NVIDIA_API_KEY", env.get("NVIDIA_MODEL") or model
    return "GENIE_API_KEY", model


def quota_readiness(
    headers: Mapping[str, str],
    *,
    declared_rpm: int | None = None,
    declared_source: str | None = None,
    required_burst: int = WORST_CASE_REQUESTS_PER_TURN,
) -> dict[str, Any]:
    """Classify quota evidence without inventing it.

    ``ready`` is ``None`` when nothing is known: absent headers are neither a
    failure nor proof of unlimited quota. An operator may instead declare the
    limit shown for their account, which is recorded as declared, not observed.
    """

    observed = {
        key.lower(): str(value)
        for key, value in headers.items()
        if key.lower().startswith(("x-ratelimit-limit", "x-ratelimit-remaining"))
    }
    if observed:
        remaining = [value for key, value in observed.items() if "remaining" in key]
        exhausted = any(value.isdigit() and int(value) == 0 for value in remaining)
        return {"status": "observed", "ready": not exhausted, "headers": observed}
    if declared_rpm is not None and declared_source and declared_source.strip():
        return {
            "status": "declared",
            "ready": declared_rpm >= required_burst,
            "requests_per_minute": declared_rpm,
            "source": declared_source.strip()[:200],
        }
    return {"status": "unobservable", "ready": None, "headers": {}}


async def bounded_provider_call(  # noqa: UP047 - supports Python 3.12 and the shared TypeVar API
    operation: Callable[[], Awaitable[T]],
    *,
    quota: ProviderQuota | None = None,
    attempts: int = 2,
    max_sleep_seconds: float = 5.0,
    on_retry: Callable[[int, float | None], None] | None = None,
) -> T:
    """Run a provider operation with a bounded, header-aware retry budget.

    The operation should raise ``ProviderExhausted`` with status/header details
    for HTTP 429 responses.  Long provider reset windows fail closed rather than
    sleeping for an unbounded duration.
    """

    if attempts < 1:
        raise ValueError("attempts must be positive")
    last: ProviderExhausted | None = None
    for attempt in range(attempts):
        if quota is not None:
            quota.reserve()
        try:
            return await operation()
        except ProviderExhausted as exc:
            last = exc
            if attempt + 1 >= attempts:
                break
            delay = exc.retry_after
            if delay is None:
                delay = min(max_sleep_seconds, 0.25 * (2**attempt))
            if delay > max_sleep_seconds:
                break
            if on_retry is not None:
                on_retry(attempt + 1, delay)
            await asyncio.sleep(delay)
    assert last is not None
    raise last
