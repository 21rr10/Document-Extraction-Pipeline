"""Structured JSON logging configuration using structlog with PII redaction."""

from __future__ import annotations

import os

import structlog

from docpipe.adapters.telemetry.pii_redactor import structlog_pii_processor


def configure_logging(*, redact_pii: bool | None = None) -> None:
    """Configure structlog JSON rendering with optional automatic PII scrubbing."""
    if redact_pii is None:
        redact_pii = os.environ.get("DOCPIPE_LOG_REDACT", "true").strip().lower() != "false"

    processors: list[structlog.types.Processor] = [
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.stdlib.add_log_level,
    ]
    if redact_pii:
        processors.append(structlog_pii_processor)
    processors.append(structlog.processors.JSONRenderer())

    structlog.configure(
        processors=processors,
        cache_logger_on_first_use=False,
    )
