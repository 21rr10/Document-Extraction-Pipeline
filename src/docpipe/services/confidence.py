"""Composite confidence calibration and strict auto-approve gate."""

from __future__ import annotations

from dataclasses import dataclass

from docpipe.domain.models import FieldMetadata, GroundingStatus, ValidationPolicy
from docpipe.domain.states import DocumentState
from docpipe.services.validation import ValidationReport

_GROUNDED_OK: frozenset[GroundingStatus] = frozenset(
    {
        GroundingStatus.EXACT,
        GroundingStatus.NORMALIZED_EXACT,
        GroundingStatus.FUZZY_HIGH,
    }
)


@dataclass(frozen=True)
class ConfidenceReport:
    """Calibrated confidence score and routing decision for a processed document."""

    composite_confidence: float
    critical_grounding_ratio: float
    has_unverified_visual_fields: bool
    recommended_state: DocumentState
    gate_reasons: tuple[str, ...]


class ConfidenceScorer:
    """Combines validation, grounding, OCR quality, and retry penalties into a gate decision."""

    def __init__(self, policy: ValidationPolicy | None = None) -> None:
        self._policy = policy or ValidationPolicy()

    def score(
        self,
        *,
        validation_report: ValidationReport,
        field_metadata: tuple[FieldMetadata, ...],
        attempt_count: int = 1,
        ocr_quality: float = 1.0,
    ) -> ConfidenceReport:
        """Compute calibrated confidence and determine AUTO_APPROVED vs HITL_PENDING."""
        reasons: list[str] = []

        if field_metadata:
            grounded_ok = sum(1 for f in field_metadata if f.grounding_status in _GROUNDED_OK)
            grounding_ratio = grounded_ok / len(field_metadata)
            avg_field_conf = sum(f.confidence for f in field_metadata) / len(field_metadata)
            has_visual_only = any(
                f.grounding_status == GroundingStatus.VISUAL_ONLY_UNVERIFIED for f in field_metadata
            )
            ungrounded_fields = [
                f.field_path for f in field_metadata if f.grounding_status not in _GROUNDED_OK
            ]
        else:
            grounding_ratio = 1.0
            avg_field_conf = 1.0
            has_visual_only = False
            ungrounded_fields = []

        rule_score = 1.0
        if validation_report.has_blockers:
            rule_score = 0.0
            reasons.append("VALIDATION_BLOCKER")
        elif validation_report.warning_issues:
            # Soft warnings gently reduce confidence so policy can route edge cases.
            rule_score = max(0.5, 1.0 - (0.08 * len(validation_report.warning_issues)))
            reasons.append("VALIDATION_WARNING")

        retry_penalty = min(0.20, max(0, attempt_count - 1) * 0.08)
        if retry_penalty > 0:
            reasons.append(f"RETRY_PENALTY:{attempt_count}")

        clamped_ocr = max(0.0, min(1.0, ocr_quality))
        raw_score = (
            (0.40 * rule_score) + (0.35 * avg_field_conf) + (0.25 * clamped_ocr) - retry_penalty
        )
        composite = round(max(0.0, min(1.0, raw_score)), 4)

        if has_visual_only:
            composite = min(composite, 0.75)
            reasons.append("VISUAL_ONLY_UNVERIFIED")
        elif ungrounded_fields:
            reasons.append("UNGROUNDED_FIELDS:" + ",".join(ungrounded_fields))

        can_auto_approve = (
            not validation_report.has_blockers
            and grounding_ratio == 1.0
            and not has_visual_only
            and composite >= self._policy.auto_approve_threshold
        )
        if not can_auto_approve and composite < self._policy.auto_approve_threshold:
            reasons.append("BELOW_AUTO_APPROVE_THRESHOLD")

        return ConfidenceReport(
            composite_confidence=composite,
            critical_grounding_ratio=round(grounding_ratio, 4),
            has_unverified_visual_fields=has_visual_only,
            recommended_state=(
                DocumentState.AUTO_APPROVED if can_auto_approve else DocumentState.HITL_PENDING
            ),
            gate_reasons=tuple(reasons),
        )
