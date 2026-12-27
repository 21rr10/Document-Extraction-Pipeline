"""Operational state persistence and append-only audit log ports."""

from __future__ import annotations

from typing import Protocol

from docpipe.domain.models import AuditEvent
from docpipe.domain.states import DocumentState


class DocumentRepositoryPort(Protocol):
    """Port for durable document state and idempotency persistence."""

    def get_by_idempotency_key(self, idempotency_key: str) -> str | None:
        """Return existing document_id for the idempotency key, if present."""

    def create_run(
        self,
        document_id: str,
        artifact_sha256: str,
        idempotency_key: str,
        schema_version: str,
        initial_state: DocumentState = DocumentState.RECEIVED,
    ) -> None:
        """Persist a new document run record."""

    def transition(
        self,
        document_id: str,
        expected_state: DocumentState,
        target_state: DocumentState,
    ) -> None:
        """Atomically transition state using optimistic concurrency check."""


class AuditLogPort(Protocol):
    """Append-only audit log port (intentionally exposes no update/delete)."""

    def append(self, event: AuditEvent) -> None:
        """Append an immutable audit event."""
