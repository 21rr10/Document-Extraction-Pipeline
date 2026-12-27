"""Bounded self-healing retry loop with targeted error feedback and tier escalation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel

from docpipe.domain.models import ModelTier, ValidationIssue
from docpipe.services.extraction import ExtractionBundle
from docpipe.services.validation import ValidationReport, ValidationService


class RetryTerminationReason(StrEnum):
    """Reason the self-healing retry loop stopped."""

    PASSED = "PASSED"
    MAX_RETRIES_EXHAUSTED = "MAX_RETRIES_EXHAUSTED"
    OSCILLATION_DETECTED = "OSCILLATION_DETECTED"


@dataclass(frozen=True)
class RetryOutcome:
    """Final extraction/validation state plus full attempt history for auditing."""

    final_bundle: ExtractionBundle
    final_report: ValidationReport
    history: tuple[tuple[ExtractionBundle, ValidationReport], ...]
    termination_reason: RetryTerminationReason


def format_blocker_feedback(blockers: tuple[ValidationIssue, ...]) -> tuple[str, ...]:
    """Format concise, targeted repair diagnostics for only failed BLOCKER rules."""
    messages: list[str] = []
    for issue in blockers:
        detail = f"[{issue.rule_id}] {issue.field_path}: {issue.message}"
        if issue.expected is not None and issue.actual is not None:
            detail += f" (expected={issue.expected}, actual={issue.actual})"
        messages.append(detail)
    return tuple(messages)


def escalate_tier(current: ModelTier, *, tier_3_enabled: bool = False) -> ModelTier:
    """Escalate logical model tier after a deterministic validation failure."""
    if current == ModelTier.TIER_1:
        return ModelTier.TIER_2
    if current == ModelTier.TIER_2 and tier_3_enabled:
        return ModelTier.TIER_3
    return current


ExtractAttemptFn = Callable[[ModelTier, tuple[str, ...], int], ExtractionBundle]


class SelfHealingRetryRunner:
    """Re-runs extraction with targeted BLOCKER diagnostics until valid or bounded out."""

    def __init__(
        self,
        validator: ValidationService,
        *,
        max_retries: int = 2,
        tier_3_enabled: bool = False,
    ) -> None:
        self._validator = validator
        self._max_retries = max_retries
        self._tier_3_enabled = tier_3_enabled

    def run(
        self,
        extract_fn: ExtractAttemptFn,
        *,
        initial_tier: ModelTier = ModelTier.TIER_1,
    ) -> RetryOutcome:
        """Execute initial extraction and bounded self-healing retries."""
        history: list[tuple[ExtractionBundle, ValidationReport]] = []
        seen_signatures: set[str] = set()
        current_tier = initial_tier
        feedback: tuple[str, ...] = ()

        for attempt_idx in range(1, self._max_retries + 2):
            bundle = extract_fn(current_tier, feedback, attempt_idx)
            # Always re-run 100% of deterministic validation rules after every attempt.
            data: BaseModel = bundle.data
            report = self._validator.validate(data)
            history.append((bundle, report))

            if not report.has_blockers:
                return RetryOutcome(
                    final_bundle=bundle,
                    final_report=report,
                    history=tuple(history),
                    termination_reason=RetryTerminationReason.PASSED,
                )

            sig = report.issue_signature
            if sig in seen_signatures:
                return RetryOutcome(
                    final_bundle=bundle,
                    final_report=report,
                    history=tuple(history),
                    termination_reason=RetryTerminationReason.OSCILLATION_DETECTED,
                )
            seen_signatures.add(sig)

            if attempt_idx > self._max_retries:
                break

            feedback = format_blocker_feedback(report.blocker_issues)
            current_tier = escalate_tier(current_tier, tier_3_enabled=self._tier_3_enabled)

        last_bundle, last_report = history[-1]
        return RetryOutcome(
            final_bundle=last_bundle,
            final_report=last_report,
            history=tuple(history),
            termination_reason=RetryTerminationReason.MAX_RETRIES_EXHAUSTED,
        )
