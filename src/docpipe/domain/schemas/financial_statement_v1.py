"""Canonical v1 schema for Multi-Page Financial Statements."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import Field, field_validator

from docpipe.domain.errors import DomainValidationError
from docpipe.domain.models import FrozenModel, ScaleUnit
from docpipe.domain.money import ISO_4217_CODES, CurrencyCode, Money, parse_strict_decimal


class StatementType(StrEnum):
    """Supported financial statement types."""

    BALANCE_SHEET = "BALANCE_SHEET"
    INCOME_STATEMENT = "INCOME_STATEMENT"
    CASH_FLOW = "CASH_FLOW"
    BANK_STATEMENT = "BANK_STATEMENT"


class StatementLineItem(FrozenModel):
    """Single row inside a financial statement section."""

    section: str = Field(min_length=1)
    label: str = Field(min_length=1)
    amount: Money
    prior_period_amount: Money | None = None
    page_number: int = Field(ge=1)
    is_total: bool = False


class FinancialStatementV1(FrozenModel):
    """Version 1 contract for extracted Financial Statements."""

    schema_version: str = Field(
        default="financial_statement_v1",
        pattern=r"^financial_statement_v1$",
    )
    statement_type: StatementType
    entity_name: str = Field(min_length=1)
    period_start: date | None = None
    period_end: date
    currency: CurrencyCode
    scale_unit: ScaleUnit = ScaleUnit.UNITS
    line_items: tuple[StatementLineItem, ...] = ()
    total_assets: Money | None = None
    total_liabilities: Money | None = None
    total_equity: Money | None = None
    total_revenue: Money | None = None
    net_income: Money | None = None
    rounding_note: str | None = None
    page_count: int = Field(ge=1)

    @field_validator("currency", mode="before")
    @classmethod
    def _validate_currency(cls, value: object) -> str:
        if not isinstance(value, str):
            raise DomainValidationError("currency must be a 3-letter ISO-4217 string.")
        normalized = value.strip().upper()
        if normalized not in ISO_4217_CODES:
            raise DomainValidationError(f"Unsupported ISO-4217 currency code: {normalized!r}.")
        return normalized


def scale_factor(unit: ScaleUnit) -> Decimal:
    """Return exact Decimal multiplier for a financial statement ScaleUnit."""
    mapping: dict[ScaleUnit, Decimal] = {
        ScaleUnit.UNITS: Decimal("1"),
        ScaleUnit.THOUSANDS: Decimal("1000"),
        ScaleUnit.MILLIONS: Decimal("1000000"),
        ScaleUnit.BILLIONS: Decimal("1000000000"),
    }
    return parse_strict_decimal(mapping[unit])
