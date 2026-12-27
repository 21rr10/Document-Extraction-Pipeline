"""Decimal-safe monetary value object and ISO-4217 validation."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator

from docpipe.domain.errors import CurrencyMismatchError, DomainValidationError

# Common ISO-4217 currency codes; extensible via configuration in later phases.
ISO_4217_CODES: frozenset[str] = frozenset(
    {
        "AED",
        "AUD",
        "BRL",
        "CAD",
        "CHF",
        "CNY",
        "DKK",
        "EUR",
        "GBP",
        "HKD",
        "IDR",
        "ILS",
        "INR",
        "JPY",
        "KRW",
        "MXN",
        "MYR",
        "NOK",
        "NZD",
        "PHP",
        "PLN",
        "SAR",
        "SEK",
        "SGD",
        "THB",
        "TRY",
        "TWD",
        "USD",
        "VND",
        "ZAR",
    }
)


def parse_strict_decimal(value: object) -> Decimal:
    """Convert non-float inputs to a finite Decimal, rejecting floats and bools."""
    if isinstance(value, bool):
        raise DomainValidationError(
            "Boolean values are not valid monetary amounts.",
            context={"received_type": type(value).__name__},
        )
    if isinstance(value, float):
        raise DomainValidationError(
            "Floating-point values are forbidden for monetary amounts; use Decimal or str.",
            context={"received_value": repr(value)},
        )
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, str)):
        raw = value.strip() if isinstance(value, str) else str(value)
        if not raw:
            raise DomainValidationError("Empty string is not a valid Decimal.")
        try:
            dec = Decimal(raw)
        except InvalidOperation as exc:
            raise DomainValidationError(
                f"Cannot parse Decimal from {raw!r}.",
                context={"received_value": raw},
            ) from exc
    else:
        raise DomainValidationError(
            f"Unsupported type for Decimal: {type(value).__name__}.",
            context={"received_type": type(value).__name__},
        )

    if not dec.is_finite():
        raise DomainValidationError(
            f"Non-finite Decimal values are forbidden: {dec}.",
            context={"received_value": str(dec)},
        )
    return dec


CurrencyCode = Annotated[str, Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")]


class Money(BaseModel):
    """Immutable, exact-precision monetary value bound to an ISO-4217 currency."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    amount: Decimal
    currency: CurrencyCode

    @field_validator("amount", mode="before")
    @classmethod
    def _validate_amount(cls, value: object) -> Decimal:
        return parse_strict_decimal(value)

    @field_validator("currency", mode="before")
    @classmethod
    def _validate_currency(cls, value: object) -> str:
        if not isinstance(value, str):
            raise DomainValidationError(
                "Currency must be a 3-letter ISO-4217 string.",
                context={"received_type": type(value).__name__},
            )
        normalized = value.strip().upper()
        if normalized not in ISO_4217_CODES:
            raise DomainValidationError(
                f"Unsupported ISO-4217 currency code: {normalized!r}.",
                context={"currency": normalized},
            )
        return normalized

    def _assert_same_currency(self, other: Money) -> None:
        if self.currency != other.currency:
            raise CurrencyMismatchError(
                f"Cannot combine {self.currency} with {other.currency}.",
                context={"left_currency": self.currency, "right_currency": other.currency},
            )

    def __add__(self, other: Money) -> Money:
        self._assert_same_currency(other)
        return Money(amount=self.amount + other.amount, currency=self.currency)

    def __sub__(self, other: Money) -> Money:
        self._assert_same_currency(other)
        return Money(amount=self.amount - other.amount, currency=self.currency)

    def __neg__(self) -> Money:
        return Money(amount=-self.amount, currency=self.currency)

    def __abs__(self) -> Money:
        return Money(amount=abs(self.amount), currency=self.currency)

    def multiply(self, factor: Decimal | int | str) -> Money:
        """Multiply this monetary amount by a finite scalar factor."""
        dec_factor = parse_strict_decimal(factor)
        return Money(amount=self.amount * dec_factor, currency=self.currency)

    def quantize(self, quantum: Decimal = Decimal("0.01")) -> Money:
        """Round using documented ROUND_HALF_UP accounting convention."""
        dec_quantum = parse_strict_decimal(quantum)
        return Money(
            amount=self.amount.quantize(dec_quantum, rounding=ROUND_HALF_UP),
            currency=self.currency,
        )

    @classmethod
    def zero(cls, currency: str = "USD") -> Money:
        """Construct a zero-value Money object for the given currency."""
        return cls(amount=Decimal("0.00"), currency=currency)
