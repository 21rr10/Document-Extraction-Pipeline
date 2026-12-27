"""Token-bucket rate limiter tracking RPM, TPM, and RPD per model tier."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from docpipe.domain.errors import QuotaExhaustedError
from docpipe.domain.models import ModelTier


@dataclass(frozen=True)
class RateLimitQuota:
    """Rate limits enforced for a logical model tier."""

    requests_per_minute: int = 15
    tokens_per_minute: int = 250_000
    requests_per_day: int = 500


DEFAULT_FREE_TIER_QUOTAS: dict[ModelTier, RateLimitQuota] = {
    ModelTier.TIER_1: RateLimitQuota(
        requests_per_minute=15,
        tokens_per_minute=250_000,
        requests_per_day=500,
    ),
    ModelTier.TIER_2: RateLimitQuota(
        requests_per_minute=10,
        tokens_per_minute=250_000,
        requests_per_day=250,
    ),
    ModelTier.TIER_3: RateLimitQuota(
        requests_per_minute=5,
        tokens_per_minute=125_000,
        requests_per_day=100,
    ),
}


class RateLimiter:
    """Thread-safe sliding-window RPM/TPM/RPD limiter with injectable clock."""

    def __init__(
        self,
        quotas: dict[ModelTier, RateLimitQuota] | None = None,
        *,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self._quotas = quotas or dict(DEFAULT_FREE_TIER_QUOTAS)
        self._clock = clock or time.monotonic
        self._sleep = sleep_fn or time.sleep
        self._lock = threading.Lock()
        self._minute_requests: dict[ModelTier, list[float]] = {}
        self._minute_tokens: dict[ModelTier, list[tuple[float, int]]] = {}
        self._day_requests: dict[ModelTier, list[float]] = {}

    def _prune(self, tier: ModelTier, now: float) -> None:
        min_cutoff = now - 60.0
        day_cutoff = now - 86_400.0
        self._minute_requests[tier] = [
            ts for ts in self._minute_requests.get(tier, []) if ts > min_cutoff
        ]
        self._minute_tokens[tier] = [
            pair for pair in self._minute_tokens.get(tier, []) if pair[0] > min_cutoff
        ]
        self._day_requests[tier] = [
            ts for ts in self._day_requests.get(tier, []) if ts > day_cutoff
        ]

    def acquire(
        self,
        tier: ModelTier,
        estimated_tokens: int = 0,
        *,
        wait: bool = False,
        max_wait_seconds: float = 65.0,
    ) -> float:
        """Reserve quota for one request; returns seconds slept.

        Raises ``QuotaExhaustedError`` when daily quota is exceeded or when
        ``wait=False`` and minute quota is full.
        """
        quota = self._quotas[tier]
        deadline = self._clock() + max_wait_seconds
        total_slept = 0.0

        while True:
            with self._lock:
                now = self._clock()
                self._prune(tier, now)

                day_reqs = self._day_requests[tier]
                if len(day_reqs) >= quota.requests_per_day:
                    raise QuotaExhaustedError(
                        f"Daily request quota ({quota.requests_per_day}) "
                        f"exhausted for {tier.value}.",
                        context={"tier": tier.value, "limit": "RPD"},
                    )

                min_reqs = self._minute_requests[tier]
                min_toks = self._minute_tokens[tier]
                used_tokens = sum(tok for _, tok in min_toks)

                rpm_ok = len(min_reqs) < quota.requests_per_minute
                tpm_ok = (used_tokens + estimated_tokens) <= quota.tokens_per_minute

                if rpm_ok and tpm_ok:
                    self._minute_requests[tier].append(now)
                    self._minute_tokens[tier].append((now, max(0, estimated_tokens)))
                    self._day_requests[tier].append(now)
                    return total_slept

                oldest = min_reqs[0] if min_reqs else now
                wait_for = max(0.05, (oldest + 60.0) - now)

            if not wait or (self._clock() + wait_for) > deadline:
                limit_name = "RPM" if not rpm_ok else "TPM"
                raise QuotaExhaustedError(
                    f"Minute {limit_name} quota reached for {tier.value}.",
                    context={"tier": tier.value, "limit": limit_name},
                )

            self._sleep(wait_for)
            total_slept += wait_for
