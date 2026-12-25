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
    # Consecutive turns that ended in a provider 429; the breaker stops the run.
    consecutive_rate_limits: int = 0
    max_consecutive_rate_limits: int = 3
    recent_requests: list[tuple[float, int]] = field(default_factory=list)

    def pacing_delay(self, *, burst: int = 1, now: float | None = None) -> float:
        """Seconds to wait so ``burst`` more requests stay inside the declared RPM."""

        current = time.time() if now is None else now
        cooldown = max(0.0, (self.reset_at or 0.0) - current)
        if cooldown:
            cooldown += 0.1  # never wake a moment before the reset
        if cooldown > MAX_COOLDOWN_SECONDS:
            # Too long to wait out: ``reserve`` refuses instead of sleeping.
            return 0.0
        if self.requests_per_minute is None:
            return cooldown
        return max(cooldown, self._window_delay(burst, current))

    def _window_delay(self, burst: int, current: float) -> float:
        assert self.requests_per_minute is not None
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
        if self.consecutive_rate_limits >= self.max_consecutive_rate_limits:
            return False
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
            raise ProviderExhausted(
                "provider kept returning HTTP 429; the run was stopped"
                if self.consecutive_rate_limits >= self.max_consecutive_rate_limits
                else "provider quota exhausted or still resetting"
            )
        self.requests_used += requests
        self.tokens_used += tokens
        self.recent_requests.append((time.time(), requests))

    def record_usage(
        self, *, input_tokens: int | None = 0, output_tokens: int | None = 0, incomplete: bool = False
    ) -> None:
        """Count reported tokens; reasoning is already inside ``output_tokens``."""

        if incomplete or input_tokens is None or output_tokens is None:
            self.unknown_usage_count += 1
        self.tokens_used += max(0, int(input_tokens or 0)) + max(0, int(output_tokens or 0))

    def reconcile_requests(self, actual_requests: int, *, reserved_requests: int = 1) -> None:
        """Replace a provisional chat reservation with provider request usage."""

        delta = max(0, int(actual_requests)) - max(0, int(reserved_requests))
        self.requests_used = max(0, self.requests_used + delta)
        if delta > 0:
            self.recent_requests.append((time.time(), delta))

    def record_turn(self, *, rate_limited: bool, retry_after: float | None = None, now: float | None = None) -> None:
        """Back off after a provider 429 and open the breaker when they persist."""

        if not rate_limited:
            self.consecutive_rate_limits = 0
            return
        self.consecutive_rate_limits += 1
        current = time.time() if now is None else now
        # NVIDIA sends no reset time, so wait a full window rather than guess lower.
        self.reset_at = max(self.reset_at or 0.0, current + max(60.0, retry_after or 0.0))

    def observe_headers(self, headers: Mapping[str, str]) -> float | None:
        delay = reset_seconds(headers)
        if delay is not None:
            self.reset_at = time.time() + delay
        return delay


NVIDIA_BUILD_HOST = "integrate.api.nvidia.com"
MAX_COOLDOWN_SECONDS = 120.0
# Pacing chosen by us for an unverified account. It is not a provider limit.
UNVERIFIED_PACING_RPM = 20


def worst_case_requests_per_turn(max_retries: int = 1) -> int:
    """A first request and one schema repair, each with its own bounded retries."""

    return 2 * (1 + max(0, max_retries))


# Matches the backend default of GENIE_PROVIDER_MAX_RETRIES=1.
WORST_CASE_REQUESTS_PER_TURN = worst_case_requests_per_turn()


@dataclass(frozen=True)
class QuotaPolicy:
    """How a live run may proceed: from a declared limit or an explicit override."""

    requests_per_minute: int | None
    source: str | None
    override_reason: str | None

    @property
    def permitted(self) -> bool:
        return self.basis is not None

    @property
    def basis(self) -> str | None:
        if self.source and self.requests_per_minute:
            return "declared"
        return "operator_override" if self.override_reason else None

    @property
    def pacing_rpm(self) -> int | None:
        if self.basis == "declared":
            return self.requests_per_minute
        # Accepting uncertainty never buys a faster pace, so this can only lower it.
        return min(self.requests_per_minute or UNVERIFIED_PACING_RPM, UNVERIFIED_PACING_RPM)

    def as_manifest(self) -> dict[str, Any]:
        return {
            "basis": self.basis or "none",
            # Declared or accepted, never observed from the provider itself.
            "provider_limit_observed": False,
            "pacing_requests_per_minute": self.pacing_rpm,
            "declared_source": self.source,
            "override_reason": self.override_reason,
        }


def quota_policy(env: Mapping[str, str], *, override_reason: str | None = None) -> QuotaPolicy:
    """Read the quota policy; an override needs a written reason, not just a flag."""

    raw = (env.get("EVAL_PROVIDER_RPM_LIMIT") or "").strip()
    limit = int(raw) if raw else None
    if limit is not None and limit < 1:
        raise ValueError("EVAL_PROVIDER_RPM_LIMIT must be at least 1")
    reason = (override_reason or env.get("EVAL_PROVIDER_ACCEPT_UNVERIFIED_QUOTA") or "").strip()
    if reason and (len(reason) < 10 or reason.casefold() in {"0", "1", "true", "false", "yes", "no", "on", "off"}):
        raise ValueError("the unverified-quota override needs a reason of at least 10 characters")
    source = (env.get("EVAL_PROVIDER_QUOTA_SOURCE") or "").strip()
    return QuotaPolicy(limit, source[:200] or None, reason[:200] or None)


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
    override_reason: str | None = None,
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
    if override_reason:
        # Accepting the risk does not change what is known, so ``ready`` stays None.
        return {
            "status": "unobservable",
            "ready": None,
            "headers": {},
            "operator_override": {"reason": override_reason, "pacing_requests_per_minute": UNVERIFIED_PACING_RPM},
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
