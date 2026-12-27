"""Pure Decimal deterministic validation rules for InvoiceDocumentV1."""

from __future__ import annotations

from decimal import Decimal

from docpipe.domain.models import ValidationIssue, ValidationPolicy, ValidationSeverity
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1


def _severity_for_delta(delta: Decimal, tolerance: Decimal) -> ValidationSeverity:
    abs_delta = abs(delta)
    if abs_delta <= tolerance:
        return ValidationSeverity.WARNING
    return ValidationSeverity.BLOCKER


def validate_invoice(
    invoice: InvoiceDocumentV1,
    policy: ValidationPolicy | None = None,
) -> tuple[ValidationIssue, ...]:
    """Execute all deterministic invoice math, currency, date, and tax rules."""
    cfg = policy or ValidationPolicy()
    issues: list[ValidationIssue] = []

    if not invoice.document_number.strip():
        issues.append(
            ValidationIssue(
                rule_id="INV_REQUIRED_DOC_NUMBER",
                severity=ValidationSeverity.BLOCKER,
                field_path="document_number",
                message="Invoice document_number must not be blank.",
            )
        )
    if not invoice.vendor_name.strip():
        issues.append(
            ValidationIssue(
                rule_id="INV_REQUIRED_VENDOR_NAME",
                severity=ValidationSeverity.BLOCKER,
                field_path="vendor_name",
                message="Invoice vendor_name must not be blank.",
            )
        )

    if invoice.due_date is not None and invoice.due_date < invoice.issue_date:
        issues.append(
            ValidationIssue(
                rule_id="INV_DATE_ORDER",
                severity=ValidationSeverity.BLOCKER,
                field_path="due_date",
                message="due_date must be on or after issue_date.",
                expected=f">={invoice.issue_date.isoformat()}",
                actual=invoice.due_date.isoformat(),
            )
        )

    doc_currency = invoice.currency
    summary_fields = (
        ("subtotal", invoice.subtotal.currency),
        ("tax_total", invoice.tax_total.currency),
        ("grand_total", invoice.grand_total.currency),
    )
    for field_name, field_currency in summary_fields:
        if field_currency != doc_currency:
            issues.append(
                ValidationIssue(
                    rule_id="INV_CURRENCY_MISMATCH",
                    severity=ValidationSeverity.BLOCKER,
                    field_path=field_name,
                    message=f"{field_name} currency ({field_currency}) != {doc_currency}.",
                    expected=doc_currency,
                    actual=field_currency,
                )
            )
    if invoice.header_discount is not None and invoice.header_discount.currency != doc_currency:
        issues.append(
            ValidationIssue(
                rule_id="INV_CURRENCY_MISMATCH",
                severity=ValidationSeverity.BLOCKER,
                field_path="header_discount",
                message="header_discount currency does not match document currency.",
                expected=doc_currency,
                actual=invoice.header_discount.currency,
            )
        )
    if invoice.shipping is not None and invoice.shipping.currency != doc_currency:
        issues.append(
            ValidationIssue(
                rule_id="INV_CURRENCY_MISMATCH",
                severity=ValidationSeverity.BLOCKER,
                field_path="shipping",
                message="shipping currency does not match document currency.",
                expected=doc_currency,
                actual=invoice.shipping.currency,
            )
        )

    line_sum = Decimal("0")
    for idx, item in enumerate(invoice.line_items):
        prefix = f"line_items[{idx}]"
        if item.unit_price.currency != doc_currency or item.line_total.currency != doc_currency:
            issues.append(
                ValidationIssue(
                    rule_id="INV_LINE_CURRENCY_MISMATCH",
                    severity=ValidationSeverity.BLOCKER,
                    field_path=prefix,
                    message=f"Line item currency mismatch against {doc_currency}.",
                    expected=doc_currency,
                    actual=f"unit={item.unit_price.currency},total={item.line_total.currency}",
                )
            )
        item_disc = Decimal("0")
        if item.discount is not None:
            if item.discount.currency != doc_currency:
                issues.append(
                    ValidationIssue(
                        rule_id="INV_LINE_CURRENCY_MISMATCH",
                        severity=ValidationSeverity.BLOCKER,
                        field_path=f"{prefix}.discount",
                        message="Line item discount currency mismatch.",
                        expected=doc_currency,
                        actual=item.discount.currency,
                    )
                )
            else:
                item_disc = item.discount.amount

        expected_line = (item.quantity * item.unit_price.amount) - item_disc
        line_delta = item.line_total.amount - expected_line
        if line_delta != Decimal("0"):
            issues.append(
                ValidationIssue(
                    rule_id="INV_LINE_MATH",
                    severity=_severity_for_delta(line_delta, cfg.invoice_rounding_tolerance),
                    field_path=f"{prefix}.line_total",
                    message="Line item total does not equal quantity * unit_price - discount.",
                    expected=str(expected_line),
                    actual=str(item.line_total.amount),
                    delta=str(line_delta),
                )
            )
        line_sum += item.line_total.amount

        if item.tax_rate is not None and (
            item.tax_rate < cfg.tax_rate_min or item.tax_rate > cfg.tax_rate_max
        ):
            issues.append(
                ValidationIssue(
                    rule_id="INV_TAX_RATE_BAND",
                    severity=ValidationSeverity.WARNING,
                    field_path=f"{prefix}.tax_rate",
                    message="Line item tax_rate is outside configured jurisdiction band.",
                    expected=f"[{cfg.tax_rate_min}, {cfg.tax_rate_max}]",
                    actual=str(item.tax_rate),
                )
            )

    if invoice.line_items:
        subtotal_delta = invoice.subtotal.amount - line_sum
        if subtotal_delta != Decimal("0"):
            issues.append(
                ValidationIssue(
                    rule_id="INV_SUBTOTAL_MATCH",
                    severity=_severity_for_delta(subtotal_delta, cfg.invoice_rounding_tolerance),
                    field_path="subtotal",
                    message="Invoice subtotal does not equal sum of line items.",
                    expected=str(line_sum),
                    actual=str(invoice.subtotal.amount),
                    delta=str(subtotal_delta),
                )
            )

    header_discount = invoice.header_discount.amount if invoice.header_discount else Decimal("0")
    shipping = invoice.shipping.amount if invoice.shipping else Decimal("0")
    expected_grand = invoice.subtotal.amount + invoice.tax_total.amount - header_discount + shipping
    grand_delta = invoice.grand_total.amount - expected_grand
    if grand_delta != Decimal("0"):
        issues.append(
            ValidationIssue(
                rule_id="INV_GRAND_TOTAL_MATCH",
                severity=_severity_for_delta(grand_delta, cfg.invoice_rounding_tolerance),
                field_path="grand_total",
                message="grand_total != subtotal + tax_total - header_discount + shipping.",
                expected=str(expected_grand),
                actual=str(invoice.grand_total.amount),
                delta=str(grand_delta),
            )
        )

    return tuple(issues)
