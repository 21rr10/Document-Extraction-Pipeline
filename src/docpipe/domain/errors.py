"""Typed exception hierarchy for the document extraction pipeline."""

from __future__ import annotations

from typing import ClassVar


class DocPipeError(Exception):
    """Base error for all expected pipeline failures."""

    error_code: ClassVar[str] = "DOCPIPE_ERROR"
    retryable: ClassVar[bool] = False
    http_status_hint: ClassVar[int] = 500

    def __init__(
        self,
        message: str,
        *,
        context: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.context: dict[str, str] = dict(context) if context else {}

    def to_dict(self) -> dict[str, object]:
        """Serialize error details for structured logs and audit trails."""
        return {
            "error_code": self.error_code,
            "message": self.message,
            "retryable": self.retryable,
            "http_status_hint": self.http_status_hint,
            "context": dict(self.context),
        }


class DomainValidationError(DocPipeError):
    """Raised when a domain value object or invariant is violated."""

    error_code = "DOMAIN_VALIDATION_ERROR"
    http_status_hint = 422


class CurrencyMismatchError(DomainValidationError):
    """Raised when arithmetic is attempted across different ISO-4217 currencies."""

    error_code = "CURRENCY_MISMATCH"


class IllegalStateTransitionError(DocPipeError):
    """Raised when a document state transition is not permitted."""

    error_code = "ILLEGAL_STATE_TRANSITION"
    http_status_hint = 409


class DatasetIntegrityError(DocPipeError):
    """Raised when a golden dataset manifest or fixture fails verification."""

    error_code = "DATASET_INTEGRITY_ERROR"
    http_status_hint = 422


class IngestionError(DocPipeError):
    """Raised when an incoming artifact fails safety or intake checks."""

    error_code = "INGESTION_ERROR"
    http_status_hint = 400


class UnsupportedMediaTypeError(IngestionError):
    """Raised when an artifact's detected MIME type is not allowlisted."""

    error_code = "UNSUPPORTED_MEDIA_TYPE"
    http_status_hint = 415


class ParsingError(DocPipeError):
    """Raised when a document parser fails to produce a valid IR."""

    error_code = "PARSING_ERROR"
    retryable = True
    http_status_hint = 502


class ExtractionError(DocPipeError):
    """Raised when structured extraction fails."""

    error_code = "EXTRACTION_ERROR"
    retryable = True
    http_status_hint = 502


class SchemaValidationError(ExtractionError):
    """Raised when extracted payload fails Pydantic schema validation."""

    error_code = "SCHEMA_VALIDATION_ERROR"
    retryable = True
    http_status_hint = 422


class QuotaExhaustedError(DocPipeError):
    """Raised when provider RPM/TPM/RPD quota is exhausted."""

    error_code = "QUOTA_EXHAUSTED"
    retryable = True
    http_status_hint = 429


class BudgetExceededError(DocPipeError):
    """Raised before an LLM call when the configured spend cap would be exceeded."""

    error_code = "BUDGET_EXCEEDED"
    retryable = False
    http_status_hint = 402


class StateConflictError(DocPipeError):
    """Raised on optimistic concurrency conflict during state persistence."""

    error_code = "STATE_CONFLICT"
    retryable = False
    http_status_hint = 409
