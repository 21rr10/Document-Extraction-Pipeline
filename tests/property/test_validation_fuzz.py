"""Hypothesis fuzz tests verifying math tampering never bypasses BLOCKER validation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from docpipe.domain.money import Money
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1, InvoiceLineItem
from docpipe.services.validation import ValidationService

prices = st.decimals(
    min_value=Decimal("0.01"),
    max_value=Decimal("5000.00"),
    allow_nan=False,
    allow_infinity=False,
    places=2,
)
tamper_deltas = st.decimals(
    min_value=Decimal("0.02"),
    max_value=Decimal("500.00"),
    allow_nan=False,
    allow_infinity=False,
    places=2,
)


@given(unit_price=prices, qty=st.integers(min_value=1, max_value=20), delta=tamper_deltas)
def test_mutated_grand_total_never_bypasses_blocker(
    unit_price: Decimal,
    qty: int,
    delta: Decimal,
) -> None:
    svc = ValidationService()
    line_total = (Decimal(qty) * unit_price).quantize(Decimal("0.01"))
    tax = (line_total * Decimal("0.10")).quantize(Decimal("0.01"))
    grand = line_total + tax

    valid = InvoiceDocumentV1(
        document_number="FUZZ-1",
        vendor_name="Fuzz Vendor",
        issue_date=date(2026, 6, 1),
        currency="USD",
        line_items=(
            InvoiceLineItem(
                line_number=1,
                description="Item",
                quantity=Decimal(qty),
                unit_price=Money(amount=unit_price, currency="USD"),
                line_total=Money(amount=line_total, currency="USD"),
            ),
        ),
        subtotal=Money(amount=line_total, currency="USD"),
        tax_total=Money(amount=tax, currency="USD"),
        grand_total=Money(amount=grand, currency="USD"),
    )
    assert svc.validate(valid).is_clean

    tampered = valid.model_copy(update={"grand_total": Money(amount=grand + delta, currency="USD")})
    assert svc.validate(tampered).has_blockers
