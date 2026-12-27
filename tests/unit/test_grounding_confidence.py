"""Unit tests for evidence grounding, numeric non-fuzziness, confidence gating, and provenance."""

from __future__ import annotations

import time
from datetime import date

from docpipe.domain.models import (
    BoundingBox,
    GroundingStatus,
    ParsedDocument,
    ScaleUnit,
    TextBlock,
)
from docpipe.domain.money import Money
from docpipe.domain.provenance import (
    compute_ir_sha256,
    compute_provenance_sha256,
    compute_validation_sha256,
)
from docpipe.domain.schemas.financial_statement_v1 import (
    FinancialStatementV1,
    StatementType,
)
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1
from docpipe.domain.states import DocumentState
from docpipe.services.confidence import ConfidenceScorer
from docpipe.services.grounding import GroundingService
from docpipe.services.validation import ValidationService


def _sample_invoice(
    *,
    doc_num: str = "INV-1001",
    vendor: str = "Northwind Logistics Ltd",
    subtotal: str = "1234.56",
    tax: str = "100.00",
    total: str = "1334.56",
) -> InvoiceDocumentV1:
    return InvoiceDocumentV1(
        document_number=doc_num,
        vendor_name=vendor,
        issue_date=date(2026, 12, 1),
        currency="USD",
        subtotal=Money(amount=subtotal, currency="USD"),
        tax_total=Money(amount=tax, currency="USD"),
        grand_total=Money(amount=total, currency="USD"),
    )


def _sample_ir(blocks: list[TextBlock], *, page_count: int = 1) -> ParsedDocument:
    md = "\n".join(b.text for b in blocks)
    return ParsedDocument(
        artifact_sha256="a" * 64,
        parser_name="pypdfium_fast",
        parser_version="4.30.0",
        page_count=page_count,
        markdown=md,
        text_blocks=tuple(blocks),
    )


def test_exact_grounding_and_auto_approve_gate() -> None:
    box = BoundingBox(x0=0.1, y0=0.1, x1=0.5, y1=0.15)
    parsed = _sample_ir(
        [
            TextBlock(page_number=1, text="INVOICE: INV-1001", bbox=box),
            TextBlock(page_number=1, text="Vendor: Northwind Logistics Ltd", bbox=box),
            TextBlock(page_number=1, text="Subtotal: $1,234.56  Tax: $100.00", bbox=box),
            TextBlock(page_number=1, text="Grand Total: 1.334,56 USD", bbox=box),  # EU locale
        ]
    )
    inv = _sample_invoice()
    grounding = GroundingService()
    meta = grounding.ground(inv, parsed)
    assert len(meta) == 5
    assert all(m.grounding_status != GroundingStatus.UNGROUNDED for m in meta)
    assert all(m.evidence is not None and m.evidence.bbox == box for m in meta)

    val_report = ValidationService().validate(inv)
    conf = ConfidenceScorer().score(validation_report=val_report, field_metadata=meta)
    assert conf.critical_grounding_ratio == 1.0
    assert conf.composite_confidence >= 0.90
    assert conf.recommended_state == DocumentState.AUTO_APPROVED


def test_fabricated_field_and_numeric_non_fuzziness_blocked() -> None:
    parsed = _sample_ir(
        [
            TextBlock(page_number=1, text="INV-1001 Northwind Logistics Ltd"),
            TextBlock(page_number=1, text="Subtotal: 1234.56  Tax: 100.01  Total: 1334.57"),
        ]
    )
    # Tax is 100.00 while PDF contains 100.01 -> MUST NOT fuzzy-match digits!
    inv = _sample_invoice(tax="100.00", total="1334.56")
    meta = GroundingService().ground(inv, parsed)
    by_field = {m.field_path: m for m in meta}
    assert by_field["tax_total"].grounding_status == GroundingStatus.UNGROUNDED
    assert by_field["grand_total"].grounding_status == GroundingStatus.UNGROUNDED

    val_report = ValidationService().validate(inv)
    conf = ConfidenceScorer().score(validation_report=val_report, field_metadata=meta)
    assert conf.recommended_state == DocumentState.HITL_PENDING
    assert any(r.startswith("UNGROUNDED_FIELDS:") for r in conf.gate_reasons)

    # Fabricated vendor name must also be blocked
    hallucinated = _sample_invoice(vendor="Totally Invented Corp XYZ")
    meta_h = GroundingService().ground(hallucinated, parsed)
    assert {m.field_path: m for m in meta_h}["vendor_name"].grounding_status == (
        GroundingStatus.UNGROUNDED
    )


def test_visual_only_and_statement_grounding() -> None:
    stmt = FinancialStatementV1(
        statement_type=StatementType.BALANCE_SHEET,
        entity_name="Globex Holdings",
        period_end=date(2026, 9, 30),
        currency="USD",
        scale_unit=ScaleUnit.MILLIONS,
        total_assets=Money(amount="500", currency="USD"),
        total_liabilities=Money(amount="200", currency="USD"),
        total_equity=Money(amount="300", currency="USD"),
        page_count=2,
    )
    # Markdown-only fallback (no text_blocks)
    md_only_ir = ParsedDocument(
        artifact_sha256="a" * 64,
        parser_name="docling",
        parser_version="2.x",
        page_count=2,
        markdown="Globex Holdings\nTotal Assets 500\nTotal Liabilities 200\nTotal Equity 300",
    )
    meta = GroundingService().ground(stmt, md_only_ir)
    assert all(m.grounding_status != GroundingStatus.UNGROUNDED for m in meta)

    # VISUAL_ONLY route caps confidence and forces HITL_PENDING
    vis_meta = GroundingService().ground(stmt, md_only_ir, visual_only=True)
    assert all(m.grounding_status == GroundingStatus.VISUAL_ONLY_UNVERIFIED for m in vis_meta)
    val_report = ValidationService().validate(stmt)
    vis_conf = ConfidenceScorer().score(
        validation_report=val_report,
        field_metadata=vis_meta,
        attempt_count=2,
    )
    assert vis_conf.has_unverified_visual_fields is True
    assert vis_conf.composite_confidence <= 0.75
    assert vis_conf.recommended_state == DocumentState.HITL_PENDING
    assert "VISUAL_ONLY_UNVERIFIED" in vis_conf.gate_reasons


def test_provenance_chain_reproducibility_and_latency() -> None:
    blocks = [
        TextBlock(page_number=p, text=f"Line {p}: INV-1001 Northwind Logistics Ltd 1234.56")
        for p in range(1, 11)
    ]
    blocks.append(TextBlock(page_number=10, text="Tax: 100.00 Grand Total: 1334.56"))
    parsed = _sample_ir(blocks, page_count=10)
    inv = _sample_invoice()

    t0 = time.perf_counter()
    GroundingService().ground(inv, parsed)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 50.0

    ir_sha = compute_ir_sha256(parsed)
    val_sha = compute_validation_sha256(())
    p1 = compute_provenance_sha256(
        raw_artifact_sha256="a" * 64,
        ir_sha256=ir_sha,
        prompt_sha256="b" * 64,
        model_id="gemini-helium",
        output_json_sha256="c" * 64,
        validation_sha256=val_sha,
    )
    p2 = compute_provenance_sha256(
        raw_artifact_sha256="a" * 64,
        ir_sha256=ir_sha,
        prompt_sha256="b" * 64,
        model_id="gemini-helium",
        output_json_sha256="c" * 64,
        validation_sha256=val_sha,
    )
    p3 = compute_provenance_sha256(
        raw_artifact_sha256="a" * 64,
        ir_sha256=ir_sha,
        prompt_sha256="b" * 64,
        model_id="gemini-4-hydrogen",
        output_json_sha256="c" * 64,
        validation_sha256=val_sha,
    )
    assert p1 == p2
    assert p1 != p3
    assert len(p1) == 64
