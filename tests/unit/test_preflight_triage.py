"""Unit tests for image deskew preprocessing, pre-flight profiling, and triage routing."""

from __future__ import annotations

import io
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from docpipe.adapters.parsers.image_prep import (
    estimate_skew_angle,
    normalize_image_bytes,
    normalize_scan_image,
)
from docpipe.domain.errors import ParsingError
from docpipe.domain.models import ModelTier
from docpipe.eval.dataset_loader import FixtureCategory, load_entries
from docpipe.services.preflight import DocumentClass, PreFlightService
from docpipe.services.triage import (
    ChunkingStrategy,
    ParserAdapterName,
    TriageRouter,
    load_triage_config,
)

REPO_MANIFEST = Path("datasets/manifest.json")
REPO_DATASETS_DIR = Path("datasets")


def _synthetic_text_lines_image(angle_deg: float) -> Image.Image:
    base = Image.new("L", (600, 400), color=255)
    draw = ImageDraw.Draw(base)
    for y in range(60, 340, 28):
        draw.rectangle((40, y, 560, y + 6), fill=20)
    return base.rotate(angle_deg, resample=Image.Resampling.BILINEAR, fillcolor=255)


@pytest.mark.parametrize("applied_angle", [-5.0, 4.0, 0.0])
def test_skew_estimation_and_normalization(applied_angle: float) -> None:
    img = _synthetic_text_lines_image(applied_angle)
    estimated = estimate_skew_angle(img)
    # Rotating by ``estimated`` should counter ``applied_angle``.
    assert abs(estimated + applied_angle) <= 1.0

    prepared = normalize_scan_image(img, grayscale=True, autocontrast=True, max_long_edge_px=500)
    assert max(prepared.width, prepared.height) <= 500
    assert prepared.mode == "L"
    if abs(applied_angle) > 1.0:
        assert prepared.was_deskewed is True
    else:
        assert prepared.was_deskewed is False

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    from_bytes = normalize_image_bytes(buf.getvalue())
    assert from_bytes.width == img.width


def test_mixed_digital_and_scan_pdf_routes_per_page() -> None:
    buf = io.BytesIO()
    pdf = canvas.Canvas(buf, pagesize=LETTER, invariant=1)
    # Page 1: born-digital invoice text
    pdf.drawString(48, 720, "INVOICE MIX-001 Vendor: Acme Corp Issue Date: 2026-12-01")
    pdf.drawString(48, 700, "Description: Consulting Services  Qty: 1  Total: 500.00 USD")
    pdf.showPage()
    # Page 2: pure scanned raster image with no text layer
    scan_img = _synthetic_text_lines_image(3.0)
    pdf.drawImage(ImageReader(scan_img), 50, 200, width=500, height=350)
    pdf.showPage()
    pdf.save()

    service = PreFlightService()
    profile = service.profile_bytes(buf.getvalue(), "application/pdf")
    assert profile.page_count == 2
    assert profile.is_mixed_digital_and_scan is True

    config = load_triage_config(Path("config/triage_rules.yaml"))
    plan = TriageRouter(config).route(profile)
    assert "MIXED_DIGITAL_AND_SCAN" in plan.reason_codes
    assert len(plan.page_routes) == 2
    assert plan.page_routes[0].parser != plan.page_routes[1].parser
    assert plan.page_routes[1].parser == ParserAdapterName.GEMINI_VLM_DIRECT
    assert plan.page_routes[1].enable_deskew is True


def test_preflight_corpus_routing_and_latency() -> None:
    service = PreFlightService()
    router = TriageRouter(load_triage_config(Path("config/triage_rules.yaml")))

    entries = load_entries(REPO_MANIFEST, include_adversarial=False)
    for entry in entries:
        raw = (REPO_DATASETS_DIR / entry.file_path).read_bytes()
        profile = service.profile_bytes(raw, "application/pdf")
        plan = router.route(profile)

        if entry.category == FixtureCategory.DIGITAL_INVOICE:
            assert profile.document_class == DocumentClass.DIGITAL_SIMPLE
            assert plan.parser == ParserAdapterName.PYPDFIUM_FAST
            assert plan.model_tier == ModelTier.TIER_1
        elif (
            entry.category == FixtureCategory.MULTIPAGE_INVOICE
            or entry.category == FixtureCategory.FINANCIAL_STATEMENT
        ):
            assert profile.document_class == DocumentClass.DIGITAL_COMPLEX_TABLE
            assert plan.parser == ParserAdapterName.DOCLING
        elif entry.category == FixtureCategory.SCANNED_DEGRADED:
            assert profile.document_class == DocumentClass.SCANNED_DEGRADED
            assert plan.parser == ParserAdapterName.GEMINI_VLM_DIRECT
            assert plan.enable_deskew is True

    # Latency check on a 3-page digital invoice (well under 250ms target).
    mp_entry = next(e for e in entries if e.category == FixtureCategory.MULTIPAGE_INVOICE)
    mp_bytes = (REPO_DATASETS_DIR / mp_entry.file_path).read_bytes()
    t0 = time.perf_counter()
    service.profile_bytes(mp_bytes, "application/pdf")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 250.0


def test_preflight_office_image_and_errors() -> None:
    service = PreFlightService()
    router = TriageRouter()

    docx_profile = service.profile_bytes(
        b"PK\x03\x04dummy",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    assert docx_profile.document_class == DocumentClass.MULTI_FORMAT_OFFICE
    assert router.route(docx_profile).parser == ParserAdapterName.DOCLING

    buf = io.BytesIO()
    Image.new("RGB", (100, 100), color=(255, 255, 255)).save(buf, format="PNG")
    img_profile = service.profile_bytes(buf.getvalue(), "image/png")
    assert img_profile.document_class == DocumentClass.SCANNED_DEGRADED

    with pytest.raises(ParsingError, match="Unsupported MIME"):
        service.profile_bytes(b"hello", "text/plain")
    with pytest.raises(ParsingError, match="Failed decoding image"):
        service.profile_bytes(b"not-an-image", "image/png")
    with pytest.raises(ParsingError, match="Failed opening PDF"):
        service.profile_bytes(b"not-a-pdf", "application/pdf")

    # Verify >8-page PDF triggers PAGE_WINDOW_OVERLAP chunking.
    big_pdf = io.BytesIO()
    pdf = canvas.Canvas(big_pdf, pagesize=LETTER, invariant=1)
    for idx in range(10):
        pdf.drawString(48, 720, f"Page {idx + 1}: " + ("Financial row data " * 5))
        pdf.showPage()
    pdf.save()
    big_profile = service.profile_bytes(big_pdf.getvalue(), "application/pdf")
    big_plan = router.route(big_profile)
    assert big_plan.chunking == ChunkingStrategy.PAGE_WINDOW_OVERLAP
    assert "PAGE_COUNT_CHUNKING" in big_plan.reason_codes
