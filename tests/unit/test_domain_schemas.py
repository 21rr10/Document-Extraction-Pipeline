"""Unit tests for canonical models, v1 schemas, and CLI schema export."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from docpipe.cli.main import app, export_schemas
from docpipe.domain.errors import DomainValidationError
from docpipe.domain.models import (
    BoundingBox,
    ExtractionAttempt,
    ModelTier,
    ScaleUnit,
    ValidationPolicy,
)
from docpipe.domain.money import Money
from docpipe.domain.schemas.financial_statement_v1 import (
    FinancialStatementV1,
    StatementLineItem,
    StatementType,
    scale_factor,
)
from docpipe.domain.schemas.generic_form_v1 import FormField, GenericFormV1
from docpipe.domain.schemas.invoice_v1 import DocumentKind, InvoiceDocumentV1, InvoiceLineItem


def test_bounding_box_bounds() -> None:
    box = BoundingBox(x0=0.1, y0=0.2, x1=0.8, y1=0.9)
    assert box.x0 < box.x1
    with pytest.raises(DomainValidationError):
        BoundingBox(x0=0.9, y0=0.2, x1=0.1, y1=0.9)
    with pytest.raises(DomainValidationError):
        BoundingBox(x0=0.1, y0=0.9, x1=0.8, y1=0.2)


def test_validation_policy_guards() -> None:
    policy = ValidationPolicy()
    assert policy.invoice_rounding_tolerance == Decimal("0.01")
    assert policy.statement_rounding_units == 1
    with pytest.raises(DomainValidationError):
        ValidationPolicy(invoice_rounding_tolerance=Decimal("-0.01"))
    with pytest.raises(DomainValidationError):
        ValidationPolicy(tax_rate_min=Decimal("0.40"), tax_rate_max=Decimal("0.20"))


def test_extraction_attempt_cost_guard() -> None:
    sha = "a" * 64
    form = GenericFormV1(
        form_title="Intake",
        page_count=1,
        fields=(FormField(key="name", value="Acme", page_number=1),),
    )
    attempt = ExtractionAttempt[GenericFormV1](
        attempt_number=1,
        model_tier=ModelTier.TIER_1,
        model_id="gemini-helium",
        prompt_sha256=sha,
        parsed_data=form,
        raw_json=form.model_dump_json(),
        finish_reason="STOP",
        input_tokens=100,
        output_tokens=50,
        latency_ms=250,
        estimated_cost_usd="0.00",
    )
    assert attempt.estimated_cost_usd == Decimal("0.00")
    with pytest.raises(DomainValidationError):
        ExtractionAttempt[GenericFormV1](
            attempt_number=1,
            model_tier=ModelTier.TIER_1,
            model_id="gemini-helium",
            prompt_sha256=sha,
            parsed_data=form,
            raw_json="{}",
            finish_reason="STOP",
            input_tokens=10,
            output_tokens=5,
            latency_ms=10,
            estimated_cost_usd="-0.01",
        )


def test_invoice_v1_round_trip_and_guards() -> None:
    inv = InvoiceDocumentV1(
        document_kind=DocumentKind.INVOICE,
        document_number="INV-1001",
        vendor_name="Acme Corp",
        issue_date=date(2026, 12, 1),
        due_date=date(2026, 12, 31),
        currency="usd",
        line_items=(
            InvoiceLineItem(
                line_number=1,
                description="Widget",
                quantity="2",
                unit_price=Money(amount="50.0000", currency="USD"),
                line_total=Money(amount="100.0000", currency="USD"),
                tax_rate="0.10",
            ),
        ),
        subtotal=Money(amount="100.0000", currency="USD"),
        tax_total=Money(amount="10.0000", currency="USD"),
        grand_total=Money(amount="110.0000", currency="USD"),
    )
    assert inv.currency == "USD"
    reloaded = InvoiceDocumentV1.model_validate_json(inv.model_dump_json())
    assert reloaded == inv
    assert str(reloaded.subtotal.amount) == "100.0000"

    with pytest.raises(DomainValidationError):
        InvoiceLineItem(
            line_number=1,
            description="Bad tax",
            quantity="1",
            unit_price=Money(amount="10.00", currency="USD"),
            line_total=Money(amount="10.00", currency="USD"),
            tax_rate="-0.05",
        )
    with pytest.raises(DomainValidationError):
        InvoiceDocumentV1.model_validate({**inv.model_dump(), "currency": 123})
    with pytest.raises(DomainValidationError):
        InvoiceDocumentV1.model_validate({**inv.model_dump(), "currency": "XXX"})
    with pytest.raises(ValidationError):
        InvoiceDocumentV1.model_validate({**inv.model_dump(), "unexpected": True})


def test_financial_statement_v1_and_scale_factor() -> None:
    stmt = FinancialStatementV1(
        statement_type=StatementType.BALANCE_SHEET,
        entity_name="Example Holdings Inc.",
        period_end=date(2026, 9, 30),
        currency="eur",
        scale_unit=ScaleUnit.THOUSANDS,
        line_items=(
            StatementLineItem(
                section="Assets",
                label="Cash",
                amount=Money(amount="500", currency="EUR"),
                page_number=1,
            ),
        ),
        total_assets=Money(amount="1000", currency="EUR"),
        total_liabilities=Money(amount="400", currency="EUR"),
        total_equity=Money(amount="600", currency="EUR"),
        page_count=4,
    )
    assert stmt.currency == "EUR"
    assert scale_factor(ScaleUnit.UNITS) == Decimal("1")
    assert scale_factor(ScaleUnit.THOUSANDS) == Decimal("1000")
    assert scale_factor(ScaleUnit.MILLIONS) == Decimal("1000000")
    assert scale_factor(ScaleUnit.BILLIONS) == Decimal("1000000000")

    reloaded = FinancialStatementV1.model_validate_json(stmt.model_dump_json())
    assert reloaded == stmt

    with pytest.raises(DomainValidationError):
        FinancialStatementV1.model_validate({**stmt.model_dump(), "currency": 99})
    with pytest.raises(DomainValidationError):
        FinancialStatementV1.model_validate({**stmt.model_dump(), "currency": "BAD"})


def test_cli_schemas_export(tmp_path: Path) -> None:
    written = export_schemas(tmp_path)
    assert len(written) == 3
    assert {p.name for p in written} == {
        "financial_statement_v1.schema.json",
        "generic_form_v1.schema.json",
        "invoice_v1.schema.json",
    }
    runner = CliRunner()
    result = runner.invoke(app, ["schemas", "export", "--output-dir", str(tmp_path / "cli")])
    assert result.exit_code == 0
    assert "invoice_v1.schema.json" in result.output
