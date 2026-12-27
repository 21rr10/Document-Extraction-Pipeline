"""Contract, immutability, backup, and concurrency tests for persistence adapters."""

from __future__ import annotations

import concurrent.futures
import json
import sqlite3
from pathlib import Path

import pytest

from docpipe.adapters.persistence.duckdb_analytics import (
    compute_analytics_summary,
    export_runs_parquet_or_json,
)
from docpipe.adapters.persistence.migrator import apply_migrations
from docpipe.adapters.persistence.sqlite_repo import (
    SqliteAuditLog,
    SqliteDocumentRepository,
    backup_database,
    open_sqlite_connection,
    verify_database_integrity,
)
from docpipe.domain.errors import IllegalStateTransitionError, StateConflictError
from docpipe.domain.models import (
    AuditEvent,
    BoundingBox,
    EvidenceSpan,
    FieldMetadata,
    GroundingStatus,
    ValidationIssue,
    ValidationSeverity,
)
from docpipe.domain.states import DocumentState, assert_transition
from docpipe.ports.repository import DocumentRepositoryPort


class InMemoryDocumentRepository:
    """Reference in-memory implementation of DocumentRepositoryPort."""

    def __init__(self) -> None:
        self._by_id: dict[str, DocumentState] = {}
        self._by_key: dict[str, str] = {}

    def get_by_idempotency_key(self, idempotency_key: str) -> str | None:
        return self._by_key.get(idempotency_key)

    def create_run(
        self,
        document_id: str,
        artifact_sha256: str,
        idempotency_key: str,
        schema_version: str,
        initial_state: DocumentState = DocumentState.RECEIVED,
    ) -> None:
        if document_id in self._by_id or idempotency_key in self._by_key:
            raise StateConflictError(f"Duplicate key: {idempotency_key}")
        self._by_id[document_id] = initial_state
        self._by_key[idempotency_key] = document_id

    def transition(
        self,
        document_id: str,
        expected_state: DocumentState,
        target_state: DocumentState,
    ) -> None:
        assert_transition(expected_state, target_state)
        if self._by_id.get(document_id) != expected_state:
            raise StateConflictError(f"Conflict for {document_id}")
        self._by_id[document_id] = target_state


@pytest.fixture(params=["memory", "sqlite"])
def repo(request: pytest.FixtureRequest, tmp_path: Path) -> DocumentRepositoryPort:
    if request.param == "memory":
        return InMemoryDocumentRepository()
    return SqliteDocumentRepository(tmp_path / "docpipe.db")


def test_repository_port_contract(repo: DocumentRepositoryPort) -> None:
    assert repo.get_by_idempotency_key("k1") is None
    repo.create_run("d1", "a" * 64, "k1", "invoice_v1")
    assert repo.get_by_idempotency_key("k1") == "d1"

    with pytest.raises(StateConflictError):
        repo.create_run("d2", "a" * 64, "k1", "invoice_v1")

    repo.transition("d1", DocumentState.RECEIVED, DocumentState.PREFLIGHT)
    with pytest.raises(StateConflictError):
        # Stale expected_state must fail
        repo.transition("d1", DocumentState.RECEIVED, DocumentState.QUARANTINED)
    with pytest.raises(IllegalStateTransitionError):
        repo.transition("d1", DocumentState.PREFLIGHT, DocumentState.EXPORTED)


def test_sqlite_migrations_audit_immutability_and_outcome(tmp_path: Path) -> None:
    db_path = tmp_path / "ops.db"
    repo = SqliteDocumentRepository(db_path)
    audit = SqliteAuditLog(db_path)

    # Re-applying migrations is idempotent
    conn = open_sqlite_connection(db_path)
    try:
        assert apply_migrations(conn) == []
    finally:
        conn.close()

    repo.create_run("doc-1", "a" * 64, "key-1", "invoice_v1")
    repo.transition("doc-1", DocumentState.RECEIVED, DocumentState.PREFLIGHT)
    assert repo.get_state("doc-1") == DocumentState.PREFLIGHT
    assert repo.get_state("missing") is None

    repo.save_outcome(
        document_id="doc-1",
        result_json='{"document_number":"INV-1"}',
        composite_confidence=0.96,
        provenance_sha256="b" * 64,
        validation_issues=(
            ValidationIssue(
                rule_id="INV_TAX_RATE_BAND",
                severity=ValidationSeverity.WARNING,
                field_path="tax_rate",
                message="Tax rate warning",
            ),
        ),
        field_metadata=(
            FieldMetadata(
                field_path="document_number",
                grounding_status=GroundingStatus.EXACT,
                confidence=1.0,
                evidence=EvidenceSpan(
                    page_number=1,
                    bbox=BoundingBox(x0=0.1, y0=0.1, x1=0.3, y1=0.2),
                    matched_text="INV-1",
                    match_method="exact",
                    match_score=1.0,
                ),
            ),
        ),
    )

    event = AuditEvent(
        event_id="evt-1",
        document_id="doc-1",
        actor="system",
        action="state_transition",
        previous_state=DocumentState.RECEIVED,
        new_state=DocumentState.PREFLIGHT,
    )
    audit.append(event)
    trail = audit.list_for_document("doc-1")
    assert len(trail) == 1
    assert trail[0].event_id == "evt-1"

    # Raw SQL UPDATE and DELETE must be blocked by SQLite triggers
    raw_conn = sqlite3.connect(db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            raw_conn.execute("UPDATE audit_events SET actor = 'tamper' WHERE event_id = 'evt-1'")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            raw_conn.execute("DELETE FROM audit_events WHERE event_id = 'evt-1'")
    finally:
        raw_conn.close()

    # Online backup + integrity verification
    backup_path = tmp_path / "backups" / "ops_backup.db"
    backup_database(db_path, backup_path)
    assert verify_database_integrity(db_path) is True
    assert verify_database_integrity(backup_path) is True

    # Analytics summary + JSON export
    summary = compute_analytics_summary(db_path)
    assert summary.total_runs == 1
    assert summary.avg_confidence == 0.96
    export_path = export_runs_parquet_or_json(db_path, tmp_path / "runs.json")
    exported = json.loads(export_path.read_text(encoding="utf-8"))
    assert len(exported) == 1
    assert exported[0]["document_id"] == "doc-1"


def test_sqlite_concurrent_transitions_no_lock_errors(tmp_path: Path) -> None:
    db_path = tmp_path / "concurrent.db"
    repo = SqliteDocumentRepository(db_path)

    def worker(idx: int) -> None:
        doc_id = f"doc-{idx}"
        repo.create_run(doc_id, f"{idx:064x}", f"key-{idx}", "invoice_v1")
        repo.transition(doc_id, DocumentState.RECEIVED, DocumentState.PREFLIGHT)
        repo.transition(doc_id, DocumentState.PREFLIGHT, DocumentState.PARSED)
        repo.transition(doc_id, DocumentState.PARSED, DocumentState.EXTRACTING)
        repo.transition(doc_id, DocumentState.EXTRACTING, DocumentState.VALIDATING)
        repo.transition(doc_id, DocumentState.VALIDATING, DocumentState.GROUNDING)
        repo.transition(doc_id, DocumentState.GROUNDING, DocumentState.AUTO_APPROVED)

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(worker, range(40)))

    counts = repo.count_by_state()
    assert counts == {"AUTO_APPROVED": 40}
