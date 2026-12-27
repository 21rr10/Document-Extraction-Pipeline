"""Unit tests for HITL ReviewService, lock reclamation, live re-validation, and bbox overlay."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PIL import Image

from docpipe.adapters.persistence.sqlite_repo import SqliteAuditLog, SqliteDocumentRepository
from docpipe.domain.errors import DomainValidationError, StateConflictError
from docpipe.domain.models import (
    BoundingBox,
    EvidenceSpan,
    FieldMetadata,
    GroundingStatus,
    ReviewDecision,
    ReviewItem,
)
from docpipe.domain.states import DocumentState
from docpipe.hitl.pdf_overlay import draw_evidence_overlays
from docpipe.services.review_service import ReviewService


def _seed_hitl_doc(
    repo: SqliteDocumentRepository,
    doc_id: str,
    sha_suffix: str,
    result_json: str,
) -> None:
    sha = sha_suffix.zfill(64)
    repo.create_run(
        doc_id, sha, f"key-{doc_id}", "invoice_v1", initial_state=DocumentState.RECEIVED
    )
    for src, dst in (
        (DocumentState.RECEIVED, DocumentState.PREFLIGHT),
        (DocumentState.PREFLIGHT, DocumentState.PARSED),
        (DocumentState.PARSED, DocumentState.EXTRACTING),
        (DocumentState.EXTRACTING, DocumentState.VALIDATING),
        (DocumentState.VALIDATING, DocumentState.HITL_PENDING),
    ):
        repo.transition(doc_id, src, dst)
    repo.save_outcome(
        document_id=doc_id,
        result_json=result_json,
        composite_confidence=0.65,
        provenance_sha256="c" * 64,
    )


def _invoice_json(grand_total: str) -> str:
    return json.dumps(
        {
            "schema_version": "invoice_v1",
            "document_kind": "INVOICE",
            "document_number": "INV-42",
            "vendor_name": "Acme Corp",
            "issue_date": "2026-12-01",
            "currency": "USD",
            "line_items": [],
            "subtotal": {"amount": "100.00", "currency": "USD"},
            "tax_total": {"amount": "10.00", "currency": "USD"},
            "grand_total": {"amount": grand_total, "currency": "USD"},
        }
    )


def test_priority_claim_lock_and_stale_reclamation(tmp_path: Path) -> None:
    db_path = tmp_path / "hitl.db"
    repo = SqliteDocumentRepository(db_path)
    svc = ReviewService(db_path, claim_ttl_minutes=15)

    _seed_hitl_doc(repo, "d-low", "1", _invoice_json("110.00"))
    _seed_hitl_doc(repo, "d-high", "2", _invoice_json("110.00"))

    svc.enqueue(ReviewItem(review_id="r-low", document_id="d-low", priority=50))
    svc.enqueue(
        ReviewItem(
            review_id="r-high",
            document_id="d-high",
            priority=10,
            reason_codes=("VALIDATION_BLOCKER",),
        )
    )

    queued = svc.list_queue(status="PENDING")
    assert [q.review_id for q in queued] == ["r-high", "r-low"]

    t0 = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    claimed = svc.claim_next("alice", now=t0)
    assert claimed is not None and claimed.review_id == "r-high"
    assert repo.get_state("d-high") == DocumentState.HITL_IN_REVIEW

    # Bob cannot resolve Alice's active claim
    with pytest.raises(StateConflictError, match="claimed by alice"):
        svc.resolve(ReviewDecision(review_id="r-high", reviewer_id="bob", resolution="APPROVED"))

    # After TTL expires, Bob can reclaim r-high
    t_stale = t0 + timedelta(minutes=20)
    reclaimed = svc.claim_next("bob", now=t_stale)
    assert reclaimed is not None and reclaimed.review_id == "r-high"
    assert reclaimed.claimed_by == "bob"

    # Reject unreadable transitions cleanly
    svc.resolve(
        ReviewDecision(
            review_id="r-high",
            reviewer_id="bob",
            resolution="REJECTED_UNREADABLE",
        )
    )
    assert repo.get_state("d-high") == DocumentState.HITL_REJECTED


def test_live_revalidation_override_diff_and_golden_flag(tmp_path: Path) -> None:
    db_path = tmp_path / "hitl_val.db"
    repo = SqliteDocumentRepository(db_path)
    audit = SqliteAuditLog(db_path)
    svc = ReviewService(db_path)

    _seed_hitl_doc(repo, "d-bad", "3", _invoice_json("999.00"))
    svc.enqueue(ReviewItem(review_id="r-bad", document_id="d-bad", priority=1))

    # Approving math-broken invoice without override_reason fails
    with pytest.raises(DomainValidationError, match="BLOCKER"):
        svc.resolve(ReviewDecision(review_id="r-bad", reviewer_id="alice", resolution="APPROVED"))

    # Fixing math passes live validation and records diff + golden flag
    svc.resolve(
        ReviewDecision(
            review_id="r-bad",
            reviewer_id="alice",
            resolution="CORRECTED_AND_APPROVED",
            corrected_json=_invoice_json("110.00"),
            export_to_golden=True,
        )
    )
    assert repo.get_state("d-bad") == DocumentState.HITL_APPROVED

    trail = audit.list_for_document("d-bad")
    resolved_event = trail[-1]
    assert resolved_event.action == "hitl_corrected_and_approved"
    details = json.loads(resolved_event.details_json)
    assert details["export_to_golden"] is True
    assert "grand_total" in details["diff"]

    # Already-resolved item cannot be resolved again
    with pytest.raises(StateConflictError, match="already resolved"):
        svc.resolve(ReviewDecision(review_id="r-bad", reviewer_id="alice", resolution="APPROVED"))

    # Override approval with >=15-char reason is allowed and audited
    _seed_hitl_doc(repo, "d-ovr", "4", _invoice_json("999.00"))
    svc.enqueue(ReviewItem(review_id="r-ovr", document_id="d-ovr", priority=1))
    svc.resolve(
        ReviewDecision(
            review_id="r-ovr",
            reviewer_id="alice",
            resolution="APPROVED",
            override_reason="Verified manual vendor adjustment letter on file.",
        )
    )
    assert repo.get_state("d-ovr") == DocumentState.HITL_APPROVED


def test_draw_evidence_overlays_non_mutating() -> None:
    base = Image.new("RGB", (400, 300), color=(255, 255, 255))
    box = BoundingBox(x0=0.1, y0=0.1, x1=0.5, y1=0.3)
    meta = (
        FieldMetadata(
            field_path="grand_total",
            grounding_status=GroundingStatus.EXACT,
            confidence=1.0,
            evidence=EvidenceSpan(
                page_number=1,
                bbox=box,
                matched_text="110.00",
                match_method="exact",
                match_score=1.0,
            ),
        ),
        FieldMetadata(
            field_path="vendor_name",
            grounding_status=GroundingStatus.FUZZY_HIGH,
            confidence=0.88,
            evidence=EvidenceSpan(
                page_number=1,
                bbox=BoundingBox(x0=0.1, y0=0.4, x1=0.5, y1=0.5),
                matched_text="Acme",
                match_method="fuzzy",
                match_score=0.88,
            ),
        ),
        FieldMetadata(
            field_path="ungrounded_field",
            grounding_status=GroundingStatus.UNGROUNDED,
            confidence=0.0,
            evidence=EvidenceSpan(
                page_number=1,
                bbox=BoundingBox(x0=0.1, y0=0.6, x1=0.5, y1=0.7),
                matched_text="?",
                match_method="none",
                match_score=0.0,
            ),
        ),
    )
    rendered = draw_evidence_overlays(base, meta, page_number=1)
    assert rendered.size == base.size
    assert rendered.tobytes() != base.tobytes()
    # Original image remains untouched white
    assert base.getpixel((40, 30)) == (255, 255, 255)
