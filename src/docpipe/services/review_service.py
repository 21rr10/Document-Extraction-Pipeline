"""Human-in-the-Loop (HITL) review queue, claim locks, and audited resolution service."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ValidationError

from docpipe.adapters.persistence.migrator import apply_migrations
from docpipe.adapters.persistence.sqlite_repo import (
    SqliteAuditLog,
    SqliteDocumentRepository,
    open_sqlite_connection,
)
from docpipe.domain.errors import DomainValidationError, StateConflictError
from docpipe.domain.models import AuditEvent, ReviewDecision, ReviewItem
from docpipe.domain.schemas.financial_statement_v1 import FinancialStatementV1
from docpipe.domain.schemas.generic_form_v1 import GenericFormV1
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1
from docpipe.domain.states import DocumentState
from docpipe.services.validation import ValidationService

MIN_OVERRIDE_REASON_LEN: Final[int] = 15
_SCHEMA_BY_NAME: Final[dict[str, type[BaseModel]]] = {
    "invoice_v1": InvoiceDocumentV1,
    "financial_statement_v1": FinancialStatementV1,
    "generic_form_v1": GenericFormV1,
}


def _compute_json_diff(before_json: str | None, after_json: str | None) -> dict[str, object]:
    """Compute a shallow field-level diff for immutable HITL audit records."""
    if not after_json:
        return {}
    before: dict[str, object] = json.loads(before_json) if before_json else {}
    after: dict[str, object] = json.loads(after_json)
    diff: dict[str, object] = {}
    all_keys = sorted(set(before.keys()) | set(after.keys()))
    for key in all_keys:
        if before.get(key) != after.get(key):
            diff[key] = {"before": before.get(key), "after": after.get(key)}
    return diff


class ReviewService:
    """SQLite-backed HITL review workflow enforcing locks, live validation, and audit logs."""

    def __init__(
        self,
        db_path: Path,
        *,
        validator: ValidationService | None = None,
        claim_ttl_minutes: int = 15,
    ) -> None:
        self._db_path = db_path
        self._repo = SqliteDocumentRepository(db_path)
        self._audit = SqliteAuditLog(db_path)
        self._validator = validator or ValidationService()
        self._claim_ttl = timedelta(minutes=claim_ttl_minutes)
        conn = open_sqlite_connection(self._db_path)
        try:
            apply_migrations(conn)
        finally:
            conn.close()

    def enqueue(self, item: ReviewItem) -> None:
        """Insert a document into ``hitl_queue``."""
        conn = open_sqlite_connection(self._db_path)
        try:
            conn.execute(
                """
                INSERT INTO hitl_queue (
                    review_id, document_id, priority, reason_codes_json, status
                ) VALUES (?, ?, ?, ?, 'PENDING')
                """,
                (
                    item.review_id,
                    item.document_id,
                    item.priority,
                    json.dumps(list(item.reason_codes)),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def list_queue(self, *, status: str | None = None) -> list[ReviewItem]:
        """List review items ordered by priority ascending, then oldest first."""
        conn = open_sqlite_connection(self._db_path)
        try:
            if status is not None:
                rows = conn.execute(
                    """
                    SELECT review_id, document_id, priority, reason_codes_json,
                           claimed_by, claimed_at
                    FROM hitl_queue
                    WHERE status = ?
                    ORDER BY priority ASC, created_at ASC
                    """,
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT review_id, document_id, priority, reason_codes_json,
                           claimed_by, claimed_at
                    FROM hitl_queue
                    ORDER BY priority ASC, created_at ASC
                    """
                ).fetchall()
        finally:
            conn.close()

        return [
            ReviewItem(
                review_id=str(row["review_id"]),
                document_id=str(row["document_id"]),
                priority=int(row["priority"]),
                reason_codes=tuple(json.loads(str(row["reason_codes_json"]))),
                claimed_by=str(row["claimed_by"]) if row["claimed_by"] is not None else None,
                claimed_at=(
                    datetime.fromisoformat(str(row["claimed_at"]))
                    if row["claimed_at"] is not None
                    else None
                ),
            )
            for row in rows
        ]

    def claim_next(self, reviewer_id: str, *, now: datetime | None = None) -> ReviewItem | None:
        """Atomically claim the highest-priority pending or expired-lock item."""
        ts = now or datetime.now(UTC)
        stale_cutoff = (ts - self._claim_ttl).isoformat()
        conn = open_sqlite_connection(self._db_path)
        try:
            row = conn.execute(
                """
                SELECT review_id, document_id, priority, reason_codes_json
                FROM hitl_queue
                WHERE status = 'PENDING'
                   OR (status = 'IN_REVIEW' AND claimed_at < ?)
                ORDER BY priority ASC, created_at ASC
                LIMIT 1
                """,
                (stale_cutoff,),
            ).fetchone()
            if row is None:
                return None

            review_id = str(row["review_id"])
            document_id = str(row["document_id"])
            conn.execute(
                """
                UPDATE hitl_queue
                SET status = 'IN_REVIEW', claimed_by = ?, claimed_at = ?
                WHERE review_id = ?
                """,
                (reviewer_id, ts.isoformat(), review_id),
            )
            conn.commit()
        finally:
            conn.close()

        current_state = self._repo.get_state(document_id)
        if current_state == DocumentState.HITL_PENDING:
            self._repo.transition(
                document_id,
                DocumentState.HITL_PENDING,
                DocumentState.HITL_IN_REVIEW,
            )
            self._audit.append(
                AuditEvent(
                    event_id=f"evt_{uuid.uuid4().hex[:16]}",
                    document_id=document_id,
                    actor=reviewer_id,
                    action="hitl_claimed",
                    previous_state=DocumentState.HITL_PENDING,
                    new_state=DocumentState.HITL_IN_REVIEW,
                )
            )

        return ReviewItem(
            review_id=review_id,
            document_id=document_id,
            priority=int(row["priority"]),
            reason_codes=tuple(json.loads(str(row["reason_codes_json"]))),
            claimed_by=reviewer_id,
            claimed_at=ts,
        )

    def resolve(self, decision: ReviewDecision) -> None:
        """Validate corrections live, persist resolution, and write immutable audit diff."""
        conn = open_sqlite_connection(self._db_path)
        try:
            row = conn.execute(
                """
                SELECT q.review_id, q.document_id, q.status, q.claimed_by,
                       r.schema_version, r.result_json
                FROM hitl_queue q
                JOIN document_runs r ON r.document_id = q.document_id
                WHERE q.review_id = ?
                """,
                (decision.review_id,),
            ).fetchone()
        finally:
            conn.close()

        if row is None:
            raise DomainValidationError(
                f"Review item not found: {decision.review_id}",
                context={"review_id": decision.review_id},
            )
        if str(row["status"]) == "RESOLVED":
            raise StateConflictError(
                f"Review item {decision.review_id} is already resolved.",
                context={"review_id": decision.review_id},
            )
        claimed_by = row["claimed_by"]
        if claimed_by is not None and str(claimed_by) != decision.reviewer_id:
            raise StateConflictError(
                f"Review item {decision.review_id} is claimed by {claimed_by}.",
                context={"review_id": decision.review_id, "claimed_by": str(claimed_by)},
            )

        document_id = str(row["document_id"])
        schema_version = str(row["schema_version"])
        before_json = str(row["result_json"]) if row["result_json"] is not None else None
        final_json = decision.corrected_json if decision.corrected_json is not None else before_json

        if decision.resolution in {"APPROVED", "CORRECTED_AND_APPROVED"}:
            if final_json is None:
                raise DomainValidationError("Cannot approve a document with no extracted JSON.")
            schema_cls = _SCHEMA_BY_NAME.get(schema_version)
            if schema_cls is not None:
                try:
                    parsed = schema_cls.model_validate_json(final_json)
                except ValidationError as exc:
                    raise DomainValidationError(
                        f"Corrected JSON failed {schema_version} validation: {exc}",
                        context={"review_id": decision.review_id},
                    ) from exc
                report = self._validator.validate(parsed)
                if report.has_blockers:
                    reason = (decision.override_reason or "").strip()
                    if len(reason) < MIN_OVERRIDE_REASON_LEN:
                        raise DomainValidationError(
                            "BLOCKER validation issues remain. Fix errors or supply an "
                            f"override_reason of at least {MIN_OVERRIDE_REASON_LEN} characters.",
                            context={
                                "review_id": decision.review_id,
                                "blocker_count": str(len(report.blocker_issues)),
                            },
                        )
            target_state = DocumentState.HITL_APPROVED
        else:
            target_state = DocumentState.HITL_REJECTED

        diff = _compute_json_diff(before_json, decision.corrected_json)
        conn = open_sqlite_connection(self._db_path)
        try:
            conn.execute(
                """
                UPDATE hitl_queue
                SET status = 'RESOLVED',
                    resolution = ?,
                    corrected_json = ?,
                    override_reason = ?,
                    export_to_golden = ?,
                    resolved_at = ?
                WHERE review_id = ?
                """,
                (
                    decision.resolution,
                    decision.corrected_json,
                    decision.override_reason,
                    1 if decision.export_to_golden else 0,
                    decision.decided_at.isoformat(),
                    decision.review_id,
                ),
            )
            if decision.corrected_json is not None and target_state == DocumentState.HITL_APPROVED:
                conn.execute(
                    """
                    UPDATE document_runs
                    SET result_json = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                    WHERE document_id = ?
                    """,
                    (decision.corrected_json, document_id),
                )
            conn.commit()
        finally:
            conn.close()

        current_state = self._repo.get_state(document_id)
        if current_state == DocumentState.HITL_PENDING:
            self._repo.transition(
                document_id,
                DocumentState.HITL_PENDING,
                DocumentState.HITL_IN_REVIEW,
            )
            current_state = DocumentState.HITL_IN_REVIEW
        if current_state == DocumentState.HITL_IN_REVIEW:
            self._repo.transition(document_id, current_state, target_state)

        self._audit.append(
            AuditEvent(
                event_id=f"evt_{uuid.uuid4().hex[:16]}",
                document_id=document_id,
                actor=decision.reviewer_id,
                action=f"hitl_{decision.resolution.lower()}",
                previous_state=current_state,
                new_state=target_state,
                details_json=json.dumps(
                    {
                        "review_id": decision.review_id,
                        "override_reason": decision.override_reason,
                        "export_to_golden": decision.export_to_golden,
                        "diff": diff,
                    },
                    sort_keys=True,
                ),
            )
        )
