"""Bounded linear-time PII and secret redaction for logs and trace attributes."""

from __future__ import annotations

import re
from collections.abc import Mapping, MutableMapping
from typing import Any, Final

_SECRET_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    (
        "REDACTED_API_KEY",
        re.compile(r"\b(?:AIza[0-9A-Za-z_\-]{20,}|sk-[0-9A-Za-z_\-]{20,}|ghp_[0-9A-Za-z]{20,})\b"),
    ),
    (
        "REDACTED_EMAIL",
        re.compile(r"\b[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,128}\.[A-Za-z]{2,12}\b"),
    ),
    ("REDACTED_SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("REDACTED_CARD", re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b")),
)

_SENSITIVE_KEYS: Final[frozenset[str]] = frozenset(
    {
        "api_key",
        "gemini_api_key",
        "authorization",
        "password",
        "secret",
        "token",
        "raw_document_text",
    }
)


def redact_text(value: str) -> str:
    """Scrub known secret/PII patterns from a string."""
    redacted = value
    for label, pattern in _SECRET_PATTERNS:
        redacted = pattern.sub(f"[{label}]", redacted)
    return redacted


def redact_mapping(data: Mapping[str, Any]) -> dict[str, Any]:
    """Recursively redact sensitive keys and pattern matches inside a mapping."""
    cleaned: dict[str, Any] = {}
    for key, val in data.items():
        if key.lower() in _SENSITIVE_KEYS:
            cleaned[key] = "[REDACTED_SECRET]"
        elif isinstance(val, str):
            cleaned[key] = redact_text(val)
        elif isinstance(val, Mapping):
            cleaned[key] = redact_mapping(val)
        elif isinstance(val, list):
            cleaned[key] = [redact_text(item) if isinstance(item, str) else item for item in val]
        else:
            cleaned[key] = val
    return cleaned


def structlog_pii_processor(
    logger: object,
    method_name: str,
    event_dict: MutableMapping[str, Any],
) -> MutableMapping[str, Any]:
    """Structlog processor scrubbing PII and API keys from every emitted log event."""
    _ = (logger, method_name)
    return redact_mapping(event_dict)
