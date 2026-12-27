"""Shared contract test suite executed against every DocumentParserPort adapter."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from docpipe.adapters.parsers.docling_parser import DoclingParser
from docpipe.adapters.parsers.pypdfium_fast import PyPdfiumFastParser
from docpipe.adapters.storage.local_fs import LocalFsArtifactStore
from docpipe.domain.errors import ParsingError
from docpipe.domain.models import ArtifactRef, ParsedDocument, ParseOptions
from docpipe.ports.parser import DocumentParserPort

SAMPLE_INVOICE = Path("datasets/fixtures/digital_invoice/inv_01.pdf")


class FakeParser:
    """Reference in-memory implementation of DocumentParserPort."""

    def parse(self, artifact: ArtifactRef, options: ParseOptions) -> ParsedDocument:
        return ParsedDocument(
            artifact_sha256=artifact.sha256,
            parser_name="fake",
            parser_version="1.0.0",
            page_count=1,
            markdown="## Page 1\n\nINV-001 Total 100.00 USD",
            text_blocks=(),
            tables=(),
        )


def _stub_docling_convert(pdf_path: Path, options: ParseOptions) -> dict[str, Any]:
    return {
        "page_count": 1,
        "markdown": "## Page 1\n\n| Item | Total |\n|---|---|\n| A | 100.00 |",
        "text_blocks": [
            {
                "page_number": 1,
                "text": "INV-001",
                "bbox": {"x0": 0.1, "y0": 0.1, "x1": 0.3, "y1": 0.15},
            }
        ],
        "tables": [
            {
                "table_id": "t1",
                "page_numbers": [1],
                "markdown": "| Item | Total |",
                "cells": [
                    {"row_index": 0, "col_index": 0, "text": "Item"},
                    {"row_index": 0, "col_index": 1, "text": "Total"},
                ],
            }
        ],
    }


@pytest.fixture(params=["fake", "pypdfium_fast", "docling_stub"])
def parser_and_artifact(
    request: pytest.FixtureRequest,
    tmp_path: Path,
) -> tuple[DocumentParserPort, ArtifactRef]:
    store = LocalFsArtifactStore(tmp_path / "cas")
    ref = store.put(SAMPLE_INVOICE.read_bytes(), "application/pdf", SAMPLE_INVOICE.name)
    if request.param == "fake":
        return FakeParser(), ref
    if request.param == "pypdfium_fast":
        return PyPdfiumFastParser(store), ref
    return DoclingParser(store, convert_fn=_stub_docling_convert), ref


def test_parser_contract_invariants(
    parser_and_artifact: tuple[DocumentParserPort, ArtifactRef],
) -> None:
    parser, ref = parser_and_artifact
    ir = parser.parse(ref, ParseOptions())

    assert ir.artifact_sha256 == ref.sha256
    assert ir.page_count >= 1
    assert ir.markdown.strip() != ""
    for block in ir.text_blocks:
        assert 1 <= block.page_number <= ir.page_count
        if block.bbox is not None:
            assert 0.0 <= block.bbox.x0 <= block.bbox.x1 <= 1.0
            assert 0.0 <= block.bbox.y0 <= block.bbox.y1 <= 1.0


def test_pypdfium_fast_errors(tmp_path: Path) -> None:
    store = LocalFsArtifactStore(tmp_path / "cas")
    parser = PyPdfiumFastParser(store)

    png_ref = store.put(b"\x89PNG\r\n\x1a\nfake", "image/png", "scan.png")
    with pytest.raises(ParsingError, match="only supports application/pdf"):
        parser.parse(png_ref, ParseOptions())

    bad_pdf_ref = store.put(b"not-a-pdf", "application/pdf", "bad.pdf")
    with pytest.raises(ParsingError, match="Failed opening PDF"):
        parser.parse(bad_pdf_ref, ParseOptions())


def test_docling_parser_recycle_and_errors(tmp_path: Path) -> None:
    store = LocalFsArtifactStore(tmp_path / "cas")
    ref = store.put(SAMPLE_INVOICE.read_bytes(), "application/pdf", SAMPLE_INVOICE.name)

    parser = DoclingParser(store, convert_fn=_stub_docling_convert, max_docs_per_worker=2)
    assert parser.docs_processed == 0
    assert not parser.needs_worker_recycle

    ir = parser.parse(ref, ParseOptions())
    assert len(ir.tables) == 1
    assert len(ir.tables[0].cells) == 2
    assert parser.docs_processed == 1
    assert not parser.needs_worker_recycle

    parser.parse(ref, ParseOptions())
    assert parser.needs_worker_recycle

    def _boom(path: Path, options: ParseOptions) -> dict[str, Any]:
        raise RuntimeError("mock OCR crash")

    crashing = DoclingParser(store, convert_fn=_boom)
    with pytest.raises(ParsingError, match="Docling conversion failed"):
        crashing.parse(ref, ParseOptions())
