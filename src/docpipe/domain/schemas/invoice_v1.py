"""Canonical v1 schema for Invoices and Purchase Orders."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum

from pydantic import Field, field_validator

from docpipe.domain.errors import DomainValidationError
from docpipe.domain.models import FrozenModel
from docpipe.domain.money import ISO_4217_CODES, CurrencyCode, Money, parse_strict_decimal


class DocumentKind(StrEnum):
    """Supported commercial invoice / order subtypes."""

    INVOICE = "INVOICE"
    PURCHASE_ORDER = "PURCHASE_ORDER"
    CREDIT_NOTE = "CREDIT_NOTE"


class InvoiceLineItem(FrozenModel):
    """Single line item on an invoice or purchase order."""

    line_number: int = Field(ge=1)
    description: str = Field(min_length=1)
    quantity: Decimal
    unit_price: Money
    discount: Money | None = None
    line_total: Money
    tax_rate: Decimal | None = None

    @field_validator("quantity", mode="before")
    @classmethod
    def _validate_quantity(cls, value: object) -> Decimal:
        return parse_strict_decimal(value)

    @field_validator("tax_rate", mode="before")
    @classmethod
    def _validate_tax_rate(cls, value: object) -> Decimal | None:
        if value is None:
            return None
        dec = parse_strict_decimal(value)
        if dec < Decimal("0"):
            raise DomainValidationError(f"Line item tax_rate must be non-negative: {dec}.")
        return dec


class InvoiceDocumentV1(FrozenModel):
    """Version 1 contract for extracted Invoices and Purchase Orders."""

    schema_version: str = Field(default="invoice_v1", pattern=r"^invoice_v1$")
    document_kind: DocumentKind = DocumentKind.INVOICE
    document_number: str = Field(min_length=1)
    vendor_name: str = Field(min_length=1)
    vendor_tax_id: str | None = None
    customer_name: str | None = None
    po_number: str | None = None
    issue_date: date
    due_date: date | None = None
    currency: CurrencyCode
    line_items: tuple[InvoiceLineItem, ...] = ()
    subtotal: Money
    header_discount: Money | None = None
    shipping: Money | None = None
    tax_total: Money
    grand_total: Money

    @field_validator("currency", mode="before")
    @classmethod
    def _validate_currency(cls, value: object) -> str:
        if not isinstance(value, str):
            raise DomainValidationError("currency must be a 3-letter ISO-4217 string.")
        normalized = value.strip().upper()
        if normalized not in ISO_4217_CODES:
            raise DomainValidationError(f"Unsupported ISO-4217 currency code: {normalized!r}.")
        return normalized
