"""Pre-flight spend cap guard enforcing zero-billing or credit-capped operation."""

from __future__ import annotations

import threading
from decimal import Decimal
from enum import StrEnum

from docpipe.domain.errors import BudgetExceededError
from docpipe.domain.models import ModelTier
from docpipe.domain.money import parse_strict_decimal


class BillingMode(StrEnum):
    """Supported API spend operating modes."""

    FREE_TIER = "free_tier"
    AI_PRO_CREDITS = "ai_pro_credits"


# Conservative default per-1M-token USD estimates for budget pre-checks.
DEFAULT_TOKEN_RATES_USD: dict[ModelTier, tuple[Decimal, Decimal]] = {
    ModelTier.TIER_1: (Decimal("0.00"), Decimal("0.00")),
    ModelTier.TIER_2: (Decimal("0.00"), Decimal("0.00")),
    ModelTier.TIER_3: (Decimal("1.25"), Decimal("5.00")),
}


class BudgetGuard:
    """Thread-safe pre-flight spend cap enforcing daily and monthly USD limits."""

    def __init__(
        self,
        *,
        billing_mode: BillingMode = BillingMode.FREE_TIER,
        max_daily_usd: Decimal | str = Decimal("0.00"),
        max_monthly_usd: Decimal | str = Decimal("0.00"),
        tier_3_enabled: bool = False,
        token_rates_per_million: dict[ModelTier, tuple[Decimal, Decimal]] | None = None,
    ) -> None:
        self._billing_mode = billing_mode
        self._max_daily_usd = parse_strict_decimal(max_daily_usd)
        self._max_monthly_usd = parse_strict_decimal(max_monthly_usd)
        self._tier_3_enabled = tier_3_enabled
        self._rates = token_rates_per_million or dict(DEFAULT_TOKEN_RATES_USD)
        self._lock = threading.Lock()
        self._daily_spent_usd = Decimal("0.00")
        self._monthly_spent_usd = Decimal("0.00")

    @property
    def daily_spent_usd(self) -> Decimal:
        with self._lock:
            return self._daily_spent_usd

    @property
    def monthly_spent_usd(self) -> Decimal:
        with self._lock:
            return self._monthly_spent_usd

    def estimate_cost(
        self,
        tier: ModelTier,
        input_tokens: int,
        output_tokens: int = 0,
    ) -> Decimal:
        """Compute conservative USD estimate using exact Decimal arithmetic."""
        if self._billing_mode == BillingMode.FREE_TIER and tier != ModelTier.TIER_3:
            return Decimal("0.00")
        in_rate, out_rate = self._rates[tier]
        million = Decimal("1000000")
        return (Decimal(input_tokens) * in_rate / million) + (
            Decimal(output_tokens) * out_rate / million
        )

    def check_before_call(
        self,
        tier: ModelTier,
        estimated_input_tokens: int,
        estimated_output_tokens: int = 0,
    ) -> Decimal:
        """Abort before invoking any network API if policy or cap would be breached."""
        if tier == ModelTier.TIER_3 and not self._tier_3_enabled:
            raise BudgetExceededError(
                "TIER_3 model is disabled in current billing configuration.",
                context={"tier": tier.value, "billing_mode": self._billing_mode.value},
            )

        estimate = self.estimate_cost(tier, estimated_input_tokens, estimated_output_tokens)
        with self._lock:
            if (self._daily_spent_usd + estimate) > self._max_daily_usd:
                raise BudgetExceededError(
                    f"Daily budget cap (${self._max_daily_usd}) would be exceeded.",
                    context={
                        "tier": tier.value,
                        "daily_spent_usd": str(self._daily_spent_usd),
                        "estimated_usd": str(estimate),
                    },
                )
            if (self._monthly_spent_usd + estimate) > self._max_monthly_usd:
                raise BudgetExceededError(
                    f"Monthly budget cap (${self._max_monthly_usd}) would be exceeded.",
                    context={
                        "tier": tier.value,
                        "monthly_spent_usd": str(self._monthly_spent_usd),
                        "estimated_usd": str(estimate),
                    },
                )
        return estimate

    def record_spend(self, amount_usd: Decimal | str) -> None:
        """Record actual (or estimated) spend after a completed provider call."""
        dec = parse_strict_decimal(amount_usd)
        with self._lock:
            self._daily_spent_usd += dec
            self._monthly_spent_usd += dec
