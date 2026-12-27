"""SQLite WAL repository, append-only audit log, online backup, and integrity check."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from docpipe.adapters.persistence.migrator import apply_migrations
from docpipe.domain.errors import StateConflictError
from docpipe.domain.models import (
    AuditEvent,
    FieldMetadata,
    ValidationIssue,
)
from docpipe.domain.states import DocumentState, assert_transition


def open_sqlite_connection(db_path: Path) -> sqlite3.Connection:
    """Open a WAL-mode SQLite connection with foreign keys and busy timeout."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=5.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def backup_database(source_path: Path, backup_path: Path) -> Path:
    """Create a crash-safe snapshot using the SQLite Online Backup API."""
    backup_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(source_path, timeout=5.0)
    dst = sqlite3.connect(backup_path, timeout=5.0)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return backup_path


def verify_database_integrity(db_path: Path) -> bool:
    """Run ``PRAGMA integrity_check`` and return True if database is healthy."""
    conn = sqlite3.connect(db_path, timeout=5.0)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return row is not None and str(row[0]).lower() == "ok"
    finally:
        conn.close()


class SqliteDocumentRepository:
    """ACID operational repository implementing ``DocumentRepositoryPort``."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        conn = open_sqlite_connection(self._db_path)
        try:
            apply_migrations(conn)
        finally:
            conn.close()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def get_by_idempotency_key(self, idempotency_key: str) -> str | None:
        conn = open_sqlite_connection(self._db_path)
        try:
            row = conn.execute(
                "SELECT document_id FROM document_runs WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            return str(row["document_id"]) if row is not None else None
        finally:
            conn.close()

    def get_state(self, document_id: str) -> DocumentState | None:
        conn = open_sqlite_connection(self._db_path)
        try:
            row = conn.execute(
                "SELECT state FROM document_runs WHERE document_id = ?",
                (document_id,),
            ).fetchone()
            return DocumentState(str(row["state"])) if row is not None else None
        finally:
            conn.close()

    def create_run(
        self,
        document_id: str,
        artifact_sha256: str,
        idempotency_key: str,
        schema_version: str,
        initial_state: DocumentState = DocumentState.RECEIVED,
    ) -> None:
        conn = open_sqlite_connection(self._db_path)
        try:
            conn.execute(
                """
                INSERT INTO document_runs (
                    document_id, artifact_sha256, idempotency_key, schema_version, state
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    document_id,
                    artifact_sha256,
                    idempotency_key,
                    schema_version,
                    initial_state.value,
                ),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            raise StateConflictError(
                f"Duplicate document_id or idempotency_key: {idempotency_key}",
                context={"document_id": document_id, "idempotency_key": idempotency_key},
            ) from exc
        finally:
            conn.close()

    def transition(
        self,
        document_id: str,
        expected_state: DocumentState,
        target_state: DocumentState,
    ) -> None:
        assert_transition(expected_state, target_state)
        conn = open_sqlite_connection(self._db_path)
        try:
            cursor = conn.execute(
                """
                UPDATE document_runs
                SET state = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE document_id = ? AND state = ?
                """,
                (target_state.value, document_id, expected_state.value),
            )
            if cursor.rowcount != 1:
                raise StateConflictError(
                    f"Optimistic concurrency conflict for {document_id}: "
                    f"expected {expected_state.value}.",
                    context={
                        "document_id": document_id,
                        "expected_state": expected_state.value,
                        "target_state": target_state.value,
                    },
                )
            conn.commit()
        finally:
            conn.close()

    def save_outcome(
        self,
        *,
        document_id: str,
        result_json: str,
        composite_confidence: float,
        provenance_sha256: str,
        validation_issues: tuple[ValidationIssue, ...] = (),
        field_metadata: tuple[FieldMetadata, ...] = (),
    ) -> None:
        """Persist final structured JSON, provenance hash, validation, and evidence rows."""
        conn = open_sqlite_connection(self._db_path)
        try:
            conn.execute(
                """
                UPDATE document_runs
                SET result_json = ?,
                    composite_confidence = ?,
                    provenance_sha256 = ?,
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE document_id = ?
                """,
                (result_json, composite_confidence, provenance_sha256, document_id),
            )
            conn.execute("DELETE FROM validation_issues WHERE document_id = ?", (document_id,))
            for issue in validation_issues:
                conn.execute(
                    """
                    INSERT INTO validation_issues (
                        document_id, rule_id, severity, field_path, message,
                        expected, actual, delta
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        document_id,
                        issue.rule_id,
                        issue.severity.value,
                        issue.field_path,
                        issue.message,
                        issue.expected,
                        issue.actual,
                        issue.delta,
                    ),
                )
            conn.execute("DELETE FROM evidence_spans WHERE document_id = ?", (document_id,))
            for meta in field_metadata:
                ev = meta.evidence
                bbox_json = (
                    json.dumps(ev.bbox.model_dump(mode="json"))
                    if ev is not None and ev.bbox is not None
                    else None
                )
                conn.execute(
                    """
                    INSERT INTO evidence_spans (
                        document_id, field_path, grounding_status, confidence,
                        page_number, bbox_json, matched_text, match_method, match_score
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        document_id,
                        meta.field_path,
                        meta.grounding_status.value,
                        meta.confidence,
                        ev.page_number if ev is not None else None,
                        bbox_json,
                        ev.matched_text if ev is not None else None,
                        ev.match_method if ev is not None else None,
                        ev.match_score if ev is not None else None,
                    ),
                )
            conn.commit()
        finally:
            conn.close()

    def count_by_state(self) -> dict[str, int]:
        conn = open_sqlite_connection(self._db_path)
        try:
            rows = conn.execute(
                "SELECT state, COUNT(*) AS cnt FROM document_runs GROUP BY state"
            ).fetchall()
            return {str(row["state"]): int(row["cnt"]) for row in rows}
        finally:
            conn.close()


class SqliteAuditLog:
    """Append-only audit ledger implementing ``AuditLogPort``."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        conn = open_sqlite_connection(self._db_path)
        try:
            apply_migrations(conn)
        finally:
            conn.close()

    def append(self, event: AuditEvent) -> None:
        conn = open_sqlite_connection(self._db_path)
        try:
            conn.execute(
                """
                INSERT INTO audit_events (
                    event_id, document_id, actor, action,
                    previous_state, new_state, details_json, occurred_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.event_id,
                    event.document_id,
                    event.actor,
                    event.action,
                    event.previous_state.value if event.previous_state is not None else None,
                    event.new_state.value if event.new_state is not None else None,
                    event.details_json,
                    event.occurred_at.isoformat(),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def list_for_document(self, document_id: str) -> list[AuditEvent]:
        """Read immutable audit trail for a document in chronological order."""
        conn = open_sqlite_connection(self._db_path)
        try:
            rows = conn.execute(
                """
                SELECT event_id, document_id, actor, action,
                       previous_state, new_state, details_json, occurred_at
                FROM audit_events
                WHERE document_id = ?
                ORDER BY occurred_at ASC
                """,
                (document_id,),
            ).fetchall()
            return [
                AuditEvent(
                    event_id=str(row["event_id"]),
                    document_id=str(row["document_id"]),
                    actor=str(row["actor"]),
                    action=str(row["action"]),
                    previous_state=(
                        DocumentState(str(row["previous_state"]))
                        if row["previous_state"] is not None
                        else None
                    ),
                    new_state=(
                        DocumentState(str(row["new_state"]))
                        if row["new_state"] is not None
                        else None
                    ),
                    details_json=str(row["details_json"]),
                )
                for row in rows
            ]
        finally:
            conn.close()
