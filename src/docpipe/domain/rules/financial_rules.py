"""Pure Decimal deterministic validation rules for FinancialStatementV1."""

from __future__ import annotations

from decimal import Decimal

from docpipe.domain.models import ValidationIssue, ValidationPolicy, ValidationSeverity
from docpipe.domain.schemas.financial_statement_v1 import FinancialStatementV1


def validate_financial_statement(
    statement: FinancialStatementV1,
    policy: ValidationPolicy | None = None,
) -> tuple[ValidationIssue, ...]:
    """Execute deterministic balance-sheet, currency, and date checks."""
    cfg = policy or ValidationPolicy()
    issues: list[ValidationIssue] = []

    if not statement.entity_name.strip():
        issues.append(
            ValidationIssue(
                rule_id="STMT_REQUIRED_ENTITY",
                severity=ValidationSeverity.BLOCKER,
                field_path="entity_name",
                message="Financial statement entity_name must not be blank.",
            )
        )

    if statement.period_start is not None and statement.period_end < statement.period_start:
        issues.append(
            ValidationIssue(
                rule_id="STMT_PERIOD_ORDER",
                severity=ValidationSeverity.BLOCKER,
                field_path="period_end",
                message="period_end must be on or after period_start.",
                expected=f">={statement.period_start.isoformat()}",
                actual=statement.period_end.isoformat(),
            )
        )

    doc_currency = statement.currency
    for idx, row in enumerate(statement.line_items):
        if row.amount.currency != doc_currency:
            issues.append(
                ValidationIssue(
                    rule_id="STMT_LINE_CURRENCY_MISMATCH",
                    severity=ValidationSeverity.BLOCKER,
                    field_path=f"line_items[{idx}].amount",
                    message="Statement line item currency does not match document currency.",
                    expected=doc_currency,
                    actual=row.amount.currency,
                )
            )
        if row.prior_period_amount is not None and row.prior_period_amount.currency != doc_currency:
            issues.append(
                ValidationIssue(
                    rule_id="STMT_LINE_CURRENCY_MISMATCH",
                    severity=ValidationSeverity.BLOCKER,
                    field_path=f"line_items[{idx}].prior_period_amount",
                    message="Prior period amount currency does not match document currency.",
                    expected=doc_currency,
                    actual=row.prior_period_amount.currency,
                )
            )

    summary_money = (
        ("total_assets", statement.total_assets),
        ("total_liabilities", statement.total_liabilities),
        ("total_equity", statement.total_equity),
        ("total_revenue", statement.total_revenue),
        ("net_income", statement.net_income),
    )
    for field_name, money in summary_money:
        if money is not None and money.currency != doc_currency:
            issues.append(
                ValidationIssue(
                    rule_id="STMT_CURRENCY_MISMATCH",
                    severity=ValidationSeverity.BLOCKER,
                    field_path=field_name,
                    message=f"{field_name} currency ({money.currency}) != {doc_currency}.",
                    expected=doc_currency,
                    actual=money.currency,
                )
            )

    if (
        statement.total_assets is not None
        and statement.total_liabilities is not None
        and statement.total_equity is not None
    ):
        rhs = statement.total_liabilities.amount + statement.total_equity.amount
        delta = statement.total_assets.amount - rhs
        if delta != Decimal("0"):
            unit_tolerance = Decimal(cfg.statement_rounding_units)
            severity = (
                ValidationSeverity.WARNING
                if abs(delta) <= unit_tolerance
                else ValidationSeverity.BLOCKER
            )
            issues.append(
                ValidationIssue(
                    rule_id="STMT_BALANCE_SHEET_EQUATION",
                    severity=severity,
                    field_path="total_assets",
                    message=(
                        f"Assets ({statement.total_assets.amount}) != "
                        f"Liabilities + Equity ({rhs}) in {statement.scale_unit.value}."
                    ),
                    expected=str(rhs),
                    actual=str(statement.total_assets.amount),
                    delta=str(delta),
                )
            )

    return tuple(issues)
