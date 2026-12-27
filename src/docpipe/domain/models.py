"""Canonical domain models, IR structures, validation and provenance contracts."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from docpipe.domain.errors import DomainValidationError
from docpipe.domain.money import parse_strict_decimal
from docpipe.domain.states import DocumentState

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class FrozenModel(BaseModel):
    """Base immutable, strict contract model forbidding unknown fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ScaleUnit(StrEnum):
    """Reporting scale multiplier for financial statements."""

    UNITS = "UNITS"
    THOUSANDS = "THOUSANDS"
    MILLIONS = "MILLIONS"
    BILLIONS = "BILLIONS"


class GroundingStatus(StrEnum):
    """Evidence grounding verification state for an extracted field."""

    EXACT = "EXACT"
    NORMALIZED_EXACT = "NORMALIZED_EXACT"
    FUZZY_HIGH = "FUZZY_HIGH"
    FUZZY_SUSPECT = "FUZZY_SUSPECT"
    VISUAL_ONLY_UNVERIFIED = "VISUAL_ONLY_UNVERIFIED"
    UNGROUNDED = "UNGROUNDED"


class ValidationSeverity(StrEnum):
    """Severity levels for deterministic validation findings."""

    INFO = "INFO"
    WARNING = "WARNING"
    BLOCKER = "BLOCKER"


class ModelTier(StrEnum):
    """Logical LLM routing tiers decoupled from concrete provider model names."""

    TIER_1 = "TIER_1"
    TIER_2 = "TIER_2"
    TIER_3 = "TIER_3"


class BoundingBox(FrozenModel):
    """Normalized [0.0, 1.0] page coordinates with top-left origin."""

    x0: float = Field(ge=0.0, le=1.0)
    y0: float = Field(ge=0.0, le=1.0)
    x1: float = Field(ge=0.0, le=1.0)
    y1: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_bounds(self) -> BoundingBox:
        if self.x0 > self.x1:
            raise DomainValidationError(
                f"BoundingBox x0 ({self.x0}) must be <= x1 ({self.x1}).",
            )
        if self.y0 > self.y1:
            raise DomainValidationError(
                f"BoundingBox y0 ({self.y0}) must be <= y1 ({self.y1}).",
            )
        return self


class EvidenceSpan(FrozenModel):
    """Source citation linking an extracted value back to the document."""

    page_number: int = Field(ge=1)
    bbox: BoundingBox | None = None
    matched_text: str
    match_method: str
    match_score: float = Field(ge=0.0, le=1.0)


class FieldMetadata(FrozenModel):
    """Per-field grounding and confidence metadata."""

    field_path: str = Field(min_length=1)
    grounding_status: GroundingStatus
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: EvidenceSpan | None = None


class ValidationIssue(FrozenModel):
    """Structured diagnostic emitted by a deterministic validation rule."""

    rule_id: str = Field(min_length=1)
    severity: ValidationSeverity
    field_path: str = Field(min_length=1)
    message: str = Field(min_length=1)
    expected: str | None = None
    actual: str | None = None
    delta: str | None = None


class ValidationPolicy(FrozenModel):
    """Configurable strategy controlling rounding tolerances and warning bands."""

    profile_name: str = "rounding_penny_and_unit_scaled"
    invoice_rounding_tolerance: Decimal = Decimal("0.01")
    statement_rounding_units: int = Field(default=1, ge=0)
    tax_rate_min: Decimal = Decimal("0.00")
    tax_rate_max: Decimal = Decimal("0.30")
    auto_approve_threshold: float = Field(default=0.90, ge=0.0, le=1.0)

    @field_validator("invoice_rounding_tolerance", "tax_rate_min", "tax_rate_max", mode="before")
    @classmethod
    def _validate_decimal(cls, value: object) -> Decimal:
        dec = parse_strict_decimal(value)
        if dec < Decimal("0"):
            raise DomainValidationError(
                f"Policy tolerance/rate must be non-negative: {dec}.",
            )
        return dec

    @model_validator(mode="after")
    def _validate_tax_band(self) -> ValidationPolicy:
        if self.tax_rate_min > self.tax_rate_max:
            raise DomainValidationError("tax_rate_min must be <= tax_rate_max.")
        return self


class ArtifactRef(FrozenModel):
    """Immutable pointer to a raw document in content-addressable storage."""

    sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    mime_type: str = Field(min_length=1)
    size_bytes: int = Field(ge=0)
    original_filename: str = Field(min_length=1)
    storage_uri: str = Field(min_length=1)


class ParseOptions(FrozenModel):
    """Runtime options passed to a DocumentParserPort adapter."""

    enable_ocr: bool = True
    table_mode: str = "accurate"
    timeout_seconds: int = Field(default=120, ge=1)


class TextBlock(FrozenModel):
    """Reading-ordered text block emitted by a parser."""

    page_number: int = Field(ge=1)
    text: str
    bbox: BoundingBox | None = None
    block_type: str = "text"
    ocr_confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class TableCell(FrozenModel):
    """Single cell inside a parsed table."""

    row_index: int = Field(ge=0)
    col_index: int = Field(ge=0)
    text: str
    row_span: int = Field(default=1, ge=1)
    col_span: int = Field(default=1, ge=1)
    bbox: BoundingBox | None = None


class TableBlock(FrozenModel):
    """Structured table spanning one or more pages."""

    table_id: str = Field(min_length=1)
    page_numbers: tuple[int, ...] = Field(min_length=1)
    cells: tuple[TableCell, ...] = ()
    markdown: str = ""


class ParsedDocument(FrozenModel):
    """Canonical intermediate representation emitted by all parser adapters."""

    artifact_sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    parser_name: str = Field(min_length=1)
    parser_version: str = Field(min_length=1)
    page_count: int = Field(ge=1)
    markdown: str
    text_blocks: tuple[TextBlock, ...] = ()
    tables: tuple[TableBlock, ...] = ()


class ExtractionInput(FrozenModel):
    """Input bundle passed to a StructuredExtractorPort adapter."""

    artifact_sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    prompt_version: str = Field(min_length=1)
    schema_name: str = Field(min_length=1)
    markdown_text: str = ""
    page_image_uris: tuple[str, ...] = ()
    retry_feedback: tuple[str, ...] = ()


class ExtractionAttempt(FrozenModel, Generic[SchemaT]):  # noqa: UP046
    """Result and telemetry captured for a single LLM extraction invocation."""

    attempt_number: int = Field(ge=1)
    model_tier: ModelTier
    model_id: str = Field(min_length=1)
    prompt_sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    parsed_data: SchemaT
    raw_json: str
    finish_reason: str
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    latency_ms: int = Field(ge=0)
    estimated_cost_usd: Decimal = Decimal("0.00")

    @field_validator("estimated_cost_usd", mode="before")
    @classmethod
    def _validate_cost(cls, value: object) -> Decimal:
        dec = parse_strict_decimal(value)
        if dec < Decimal("0"):
            raise DomainValidationError("estimated_cost_usd must be non-negative.")
        return dec


class ExtractionResult(FrozenModel, Generic[SchemaT]):  # noqa: UP046
    """Final verified output envelope for a processed document."""

    document_id: str = Field(min_length=1)
    artifact_sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    schema_version: str = Field(min_length=1)
    state: DocumentState
    data: SchemaT
    field_metadata: tuple[FieldMetadata, ...] = ()
    validation_issues: tuple[ValidationIssue, ...] = ()
    composite_confidence: float = Field(ge=0.0, le=1.0)
    provenance_sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class AuditEvent(FrozenModel):
    """Append-only audit record for every pipeline and HITL transition."""

    event_id: str = Field(min_length=1)
    document_id: str = Field(min_length=1)
    actor: str = Field(min_length=1)
    action: str = Field(min_length=1)
    previous_state: DocumentState | None = None
    new_state: DocumentState | None = None
    details_json: str = "{}"
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ReviewItem(FrozenModel):
    """Item queued for Human-in-the-Loop review."""

    review_id: str = Field(min_length=1)
    document_id: str = Field(min_length=1)
    priority: int = Field(ge=0)
    reason_codes: tuple[str, ...] = ()
    claimed_by: str | None = None
    claimed_at: datetime | None = None


class ReviewDecision(FrozenModel):
    """Resolution recorded by a human reviewer."""

    review_id: str = Field(min_length=1)
    reviewer_id: str = Field(min_length=1)
    resolution: str = Field(pattern=r"^(APPROVED|CORRECTED_AND_APPROVED|REJECTED_UNREADABLE)$")
    corrected_json: str | None = None
    override_reason: str | None = None
    export_to_golden: bool = False
    decided_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
