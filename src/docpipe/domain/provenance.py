"""Deterministic SHA-256 provenance digest chaining for auditability."""

from __future__ import annotations

import hashlib
import json

from docpipe.domain.models import ParsedDocument, ValidationIssue


def sha256_text(text: str) -> str:
    """Return lowercase hex SHA-256 digest of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def compute_ir_sha256(parsed: ParsedDocument) -> str:
    """Compute canonical SHA-256 digest of a ``ParsedDocument`` IR."""
    return sha256_text(parsed.model_dump_json())


def compute_validation_sha256(issues: tuple[ValidationIssue, ...]) -> str:
    """Compute canonical SHA-256 digest of validation findings."""
    payload = json.dumps(
        [issue.model_dump(mode="json") for issue in issues],
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256_text(payload)


def compute_provenance_sha256(
    *,
    raw_artifact_sha256: str,
    ir_sha256: str,
    prompt_sha256: str,
    model_id: str,
    output_json_sha256: str,
    validation_sha256: str,
) -> str:
    """Chain all stage digests into one reproducible provenance hash."""
    chain = json.dumps(
        {
            "raw_artifact_sha256": raw_artifact_sha256,
            "ir_sha256": ir_sha256,
            "prompt_sha256": prompt_sha256,
            "model_id": model_id,
            "output_json_sha256": output_json_sha256,
            "validation_sha256": validation_sha256,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return sha256_text(chain)
