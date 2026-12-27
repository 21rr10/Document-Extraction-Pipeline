"""Deterministic validation service wrapping domain rule sets and YAML policy loading."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import BaseModel

from docpipe.domain.models import ValidationIssue, ValidationPolicy, ValidationSeverity
from docpipe.domain.rules.financial_rules import validate_financial_statement
from docpipe.domain.rules.invoice_rules import validate_invoice
from docpipe.domain.schemas.financial_statement_v1 import FinancialStatementV1
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1


def load_validation_policy(config_path: Path) -> ValidationPolicy:
    """Load and validate a YAML ``ValidationPolicy`` strategy file."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    return ValidationPolicy.model_validate(raw)


@dataclass(frozen=True)
class ValidationReport:
    """Outcome of running 100% of deterministic validation rules on a document."""

    policy_name: str
    issues: tuple[ValidationIssue, ...]

    @property
    def blocker_issues(self) -> tuple[ValidationIssue, ...]:
        return tuple(i for i in self.issues if i.severity == ValidationSeverity.BLOCKER)

    @property
    def warning_issues(self) -> tuple[ValidationIssue, ...]:
        return tuple(i for i in self.issues if i.severity == ValidationSeverity.WARNING)

    @property
    def has_blockers(self) -> bool:
        return bool(self.blocker_issues)

    @property
    def is_clean(self) -> bool:
        return not self.issues

    @property
    def issue_signature(self) -> str:
        """Deterministic SHA-256 signature of blocker issues for oscillation detection."""
        canonical = json.dumps(
            sorted(
                (i.rule_id, i.field_path, i.expected or "", i.actual or "")
                for i in self.blocker_issues
            ),
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ValidationService:
    """Executes the appropriate pure Decimal rule suite for a parsed schema."""

    def __init__(self, policy: ValidationPolicy | None = None) -> None:
        self._policy = policy or ValidationPolicy()

    @property
    def policy(self) -> ValidationPolicy:
        return self._policy

    def validate(self, document: BaseModel) -> ValidationReport:
        """Validate ``document`` against all deterministic rules for its schema."""
        if isinstance(document, InvoiceDocumentV1):
            issues = validate_invoice(document, self._policy)
        elif isinstance(document, FinancialStatementV1):
            issues = validate_financial_statement(document, self._policy)
        else:
            issues = ()
        return ValidationReport(policy_name=self._policy.profile_name, issues=issues)
