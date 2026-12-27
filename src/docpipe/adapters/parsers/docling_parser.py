"""Lazy-loaded Docling parser adapter (MIT) for complex tables, OCR, and Office docs."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from docpipe.domain.errors import ParsingError
from docpipe.domain.models import (
    ArtifactRef,
    ParsedDocument,
    ParseOptions,
    TableBlock,
    TableCell,
    TextBlock,
)
from docpipe.ports.storage import ArtifactStorePort

DoclingConvertFn = Callable[[Path, ParseOptions], dict[str, Any]]


def _default_docling_convert(pdf_path: Path, options: ParseOptions) -> dict[str, Any]:
    """Invoke the optional ``docling`` package lazily when installed."""
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
        from docling.document_converter import DocumentConverter, PdfFormatOption
    except ImportError as exc:
        raise ParsingError(
            "Docling is not installed. Install with `uv sync --extra parsing` "
            "or run batch jobs via notebooks/colab_batch_docling.ipynb.",
            context={"missing_package": "docling"},
        ) from exc

    pipeline_opts = PdfPipelineOptions()
    pipeline_opts.do_ocr = options.enable_ocr
    pipeline_opts.do_table_structure = True
    pipeline_opts.table_structure_options.mode = (
        TableFormerMode.FAST if options.table_mode == "fast" else TableFormerMode.ACCURATE
    )

    converter = DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_opts),
        }
    )
    result = converter.convert(str(pdf_path))
    doc = result.document
    markdown = doc.export_to_markdown()
    page_count = max(1, len(getattr(doc, "pages", {}) or {1: None}))
    return {
        "page_count": page_count,
        "markdown": markdown,
        "text_blocks": [],
        "tables": [],
    }


class DoclingParser:
    """Adapter wrapping Docling behind ``DocumentParserPort``.

    Supports injecting ``convert_fn`` for fast, zero-GPU contract testing and
    worker-recycle counting (``max_docs_per_worker``) to cap PyTorch memory growth.
    """

    name = "docling"
    version = "2.x"

    def __init__(
        self,
        store: ArtifactStorePort,
        *,
        convert_fn: DoclingConvertFn | None = None,
        max_docs_per_worker: int = 50,
    ) -> None:
        self._store = store
        self._convert_fn = convert_fn or _default_docling_convert
        self._max_docs_per_worker = max_docs_per_worker
        self._docs_processed = 0

    @property
    def docs_processed(self) -> int:
        return self._docs_processed

    @property
    def needs_worker_recycle(self) -> bool:
        return self._docs_processed >= self._max_docs_per_worker

    def parse(self, artifact: ArtifactRef, options: ParseOptions) -> ParsedDocument:
        """Parse a PDF/DOCX/PPTX artifact into the canonical ``ParsedDocument`` IR."""
        raw_bytes = self._store.get(artifact.sha256)
        suffix = Path(artifact.original_filename).suffix or ".pdf"

        with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
            tmp_path = Path(tmp.name)
            tmp_path.write_bytes(raw_bytes)
            try:
                payload = self._convert_fn(tmp_path, options)
            except ParsingError:
                raise
            except Exception as exc:
                raise ParsingError(
                    f"Docling conversion failed: {exc}",
                    context={"sha256": artifact.sha256},
                ) from exc

        self._docs_processed += 1

        text_blocks = tuple(
            TextBlock.model_validate(item) for item in payload.get("text_blocks", ())
        )
        tables: list[TableBlock] = []
        for tbl in payload.get("tables", ()):
            cells = tuple(TableCell.model_validate(c) for c in tbl.get("cells", ()))
            tables.append(
                TableBlock(
                    table_id=str(tbl["table_id"]),
                    page_numbers=tuple(int(p) for p in tbl["page_numbers"]),
                    cells=cells,
                    markdown=str(tbl.get("markdown", "")),
                )
            )

        return ParsedDocument(
            artifact_sha256=artifact.sha256,
            parser_name=self.name,
            parser_version=self.version,
            page_count=max(1, int(payload.get("page_count", 1))),
            markdown=str(payload.get("markdown", "")),
            text_blocks=text_blocks,
            tables=tuple(tables),
        )
