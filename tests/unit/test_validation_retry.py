"""Unit tests for deterministic rules, AST zero-float check, and self-healing retry loop."""

from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path

from docpipe.domain.models import ModelTier, ScaleUnit, ValidationPolicy, ValidationSeverity
from docpipe.domain.money import Money
from docpipe.domain.schemas.financial_statement_v1 import (
    FinancialStatementV1,
    StatementLineItem,
    StatementType,
)
from docpipe.domain.schemas.generic_form_v1 import GenericFormV1
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1, InvoiceLineItem
from docpipe.services.extraction import ExtractionBundle, ExtractionMode
from docpipe.services.retry_policy import (
    RetryTerminationReason,
    SelfHealingRetryRunner,
    escalate_tier,
)
from docpipe.services.validation import ValidationService, load_validation_policy


def _valid_invoice() -> InvoiceDocumentV1:
    return InvoiceDocumentV1(
        document_number="INV-100",
        vendor_name="Acme Corp",
        issue_date=date(2026, 12, 1),
        due_date=date(2026, 12, 31),
        currency="USD",
        line_items=(
            InvoiceLineItem(
                line_number=1,
                description="Widget",
                quantity="2",
                unit_price=Money(amount="50.00", currency="USD"),
                discount=Money(amount="5.00", currency="USD"),
                line_total=Money(amount="95.00", currency="USD"),
                tax_rate="0.10",
            ),
        ),
        subtotal=Money(amount="95.00", currency="USD"),
        header_discount=Money(amount="5.00", currency="USD"),
        shipping=Money(amount="10.00", currency="USD"),
        tax_total=Money(amount="10.00", currency="USD"),
        grand_total=Money(amount="110.00", currency="USD"),
    )


def _valid_statement() -> FinancialStatementV1:
    return FinancialStatementV1(
        statement_type=StatementType.BALANCE_SHEET,
        entity_name="Acme Group",
        period_start=date(2026, 1, 1),
        period_end=date(2026, 9, 30),
        currency="USD",
        scale_unit=ScaleUnit.THOUSANDS,
        line_items=(
            StatementLineItem(
                section="Assets",
                label="Cash",
                amount=Money(amount="500", currency="USD"),
                page_number=1,
            ),
        ),
        total_assets=Money(amount="1000", currency="USD"),
        total_liabilities=Money(amount="400", currency="USD"),
        total_equity=Money(amount="600", currency="USD"),
        page_count=2,
    )


def test_zero_float_operations_in_domain_rules() -> None:
    rules_dir = Path("src/docpipe/domain/rules")
    for py_file in rules_dir.glob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                assert not isinstance(node.value, float), f"float literal found in {py_file}"
            if isinstance(node, ast.Name):
                assert node.id != "float", f"float reference found in {py_file}"


def test_invoice_validation_rounding_policy_and_blockers() -> None:
    policy = load_validation_policy(Path("config/validation_policy.yaml"))
    svc = ValidationService(policy)
    inv = _valid_invoice()
    assert svc.validate(inv).is_clean

    # 0.01 discrepancy -> WARNING (not silently ignored, not BLOCKER)
    penny_off = inv.model_copy(update={"grand_total": Money(amount="110.01", currency="USD")})
    penny_report = svc.validate(penny_off)
    assert not penny_report.has_blockers
    assert len(penny_report.warning_issues) == 1
    assert penny_report.warning_issues[0].rule_id == "INV_GRAND_TOTAL_MATCH"

    # Under strict_zero policy, 0.01 becomes a BLOCKER
    strict = ValidationService(ValidationPolicy(invoice_rounding_tolerance=Decimal("0.00")))
    assert strict.validate(penny_off).has_blockers

    # 0.05 discrepancy -> BLOCKER
    big_off = inv.model_copy(update={"grand_total": Money(amount="110.05", currency="USD")})
    assert svc.validate(big_off).has_blockers

    # Currency, date, line-math, and tax-band violations
    bad_combo = inv.model_copy(
        update={
            "due_date": date(2026, 11, 1),
            "subtotal": Money(amount="95.00", currency="EUR"),
            "line_items": (
                inv.line_items[0].model_copy(
                    update={
                        "line_total": Money(amount="90.00", currency="USD"),
                        "tax_rate": Decimal("0.50"),
                    }
                ),
            ),
        }
    )
    combo_report = svc.validate(bad_combo)
    rule_ids = {i.rule_id for i in combo_report.issues}
    assert {"INV_DATE_ORDER", "INV_CURRENCY_MISMATCH", "INV_LINE_MATH", "INV_TAX_RATE_BAND"} <= (
        rule_ids
    )
    assert combo_report.has_blockers


def test_financial_statement_validation_and_scale_rounding() -> None:
    svc = ValidationService(load_validation_policy(Path("config/validation_policy.yaml")))
    stmt = _valid_statement()
    assert svc.validate(stmt).is_clean

    # ±1 display unit -> WARNING
    one_unit_off = stmt.model_copy(update={"total_assets": Money(amount="1001", currency="USD")})
    rep_warn = svc.validate(one_unit_off)
    assert not rep_warn.has_blockers
    assert rep_warn.warning_issues[0].severity == ValidationSeverity.WARNING

    # ±5 display units -> BLOCKER
    five_off = stmt.model_copy(update={"total_assets": Money(amount="1005", currency="USD")})
    assert svc.validate(five_off).has_blockers

    # Period order & currency mismatch
    bad_stmt = stmt.model_copy(
        update={
            "period_start": date(2026, 12, 1),
            "total_equity": Money(amount="600", currency="EUR"),
        }
    )
    bad_rules = {i.rule_id for i in svc.validate(bad_stmt).issues}
    assert {"STMT_PERIOD_ORDER", "STMT_CURRENCY_MISMATCH"} <= bad_rules

    # Generic form passes with no built-in math rules
    generic = GenericFormV1(form_title="Notes", page_count=1)
    assert svc.validate(generic).is_clean


def test_self_healing_retry_loop_repairs_escalates_and_breaks_oscillation() -> None:
    validator = ValidationService()
    valid = _valid_invoice()
    flawed = valid.model_copy(update={"grand_total": Money(amount="999.00", currency="USD")})

    # Repair succeeds on attempt 2 with tier escalation
    seen_tiers: list[ModelTier] = []
    seen_feedback: list[tuple[str, ...]] = []

    def repair_on_second(
        tier: ModelTier,
        feedback: tuple[str, ...],
        attempt_idx: int,
    ) -> ExtractionBundle:
        seen_tiers.append(tier)
        seen_feedback.append(feedback)
        doc = flawed if attempt_idx == 1 else valid
        return ExtractionBundle(
            data=doc, attempts=(), chunk_count=1, mode=ExtractionMode.TEXT_IR_ONLY
        )

    runner = SelfHealingRetryRunner(validator, max_retries=2, tier_3_enabled=True)
    outcome = runner.run(repair_on_second, initial_tier=ModelTier.TIER_1)
    assert outcome.termination_reason == RetryTerminationReason.PASSED
    assert seen_tiers == [ModelTier.TIER_1, ModelTier.TIER_2]
    assert seen_feedback[0] == ()
    assert any("INV_GRAND_TOTAL_MATCH" in msg for msg in seen_feedback[1])
    assert len(outcome.history) == 2

    # Oscillation detected immediately when identical blocker repeats
    def always_same_error(
        tier: ModelTier,
        feedback: tuple[str, ...],
        attempt_idx: int,
    ) -> ExtractionBundle:
        return ExtractionBundle(
            data=flawed,
            attempts=(),
            chunk_count=1,
            mode=ExtractionMode.TEXT_IR_ONLY,
        )

    osc_outcome = runner.run(always_same_error, initial_tier=ModelTier.TIER_1)
    assert osc_outcome.termination_reason == RetryTerminationReason.OSCILLATION_DETECTED
    assert len(osc_outcome.history) == 2

    # Distinct blocker each attempt exhausts max_retries
    def drifting_error(
        tier: ModelTier,
        feedback: tuple[str, ...],
        attempt_idx: int,
    ) -> ExtractionBundle:
        bad = valid.model_copy(
            update={"grand_total": Money(amount=str(200 + attempt_idx), currency="USD")}
        )
        return ExtractionBundle(
            data=bad, attempts=(), chunk_count=1, mode=ExtractionMode.TEXT_IR_ONLY
        )

    exhausted = runner.run(drifting_error, initial_tier=ModelTier.TIER_1)
    assert exhausted.termination_reason == RetryTerminationReason.MAX_RETRIES_EXHAUSTED
    assert len(exhausted.history) == 3

    assert escalate_tier(ModelTier.TIER_1) == ModelTier.TIER_2
    assert escalate_tier(ModelTier.TIER_2, tier_3_enabled=False) == ModelTier.TIER_2
    assert escalate_tier(ModelTier.TIER_2, tier_3_enabled=True) == ModelTier.TIER_3
