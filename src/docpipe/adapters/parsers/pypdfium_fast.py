"""Fast CPU PDF text-layer parser backed by pypdfium2 (Apache-2.0)."""

from __future__ import annotations

import pypdfium2 as pdfium

from docpipe.domain.errors import ParsingError
from docpipe.domain.models import (
    ArtifactRef,
    BoundingBox,
    ParsedDocument,
    ParseOptions,
    TableBlock,
    TextBlock,
)
from docpipe.ports.storage import ArtifactStorePort


def _clamp_norm(value: float) -> float:
    return max(0.0, min(1.0, value))


def _normalize_bbox(
    left: float,
    bottom: float,
    right: float,
    top: float,
    page_w: float,
    page_h: float,
) -> BoundingBox:
    """Convert PDF bottom-left coordinates into normalized top-left [0, 1] BoundingBox."""
    w = max(page_w, 1.0)
    h = max(page_h, 1.0)
    x0 = _clamp_norm(min(left, right) / w)
    x1 = _clamp_norm(max(left, right) / w)
    # Flip Y axis from PDF bottom-left origin to top-left origin.
    y0 = _clamp_norm((h - max(bottom, top)) / h)
    y1 = _clamp_norm((h - min(bottom, top)) / h)
    return BoundingBox(x0=round(x0, 4), y0=round(y0, 4), x1=round(x1, 4), y1=round(y1, 4))


class PyPdfiumFastParser:
    """Sub-second born-digital PDF parser implementing ``DocumentParserPort``."""

    name = "pypdfium_fast"
    version = "4.30.0"

    def __init__(self, store: ArtifactStorePort) -> None:
        self._store = store

    def parse(self, artifact: ArtifactRef, options: ParseOptions) -> ParsedDocument:
        """Extract reading-ordered text blocks and normalized Markdown from a PDF."""
        if artifact.mime_type != "application/pdf":
            raise ParsingError(
                f"PyPdfiumFastParser only supports application/pdf, got {artifact.mime_type}.",
                context={"sha256": artifact.sha256, "mime_type": artifact.mime_type},
            )

        raw_bytes = self._store.get(artifact.sha256)
        try:
            doc = pdfium.PdfDocument(raw_bytes)
        except Exception as exc:
            raise ParsingError(
                f"Failed opening PDF in PyPdfiumFastParser: {exc}",
                context={"sha256": artifact.sha256},
            ) from exc

        try:
            page_count = len(doc)
            if page_count == 0:
                raise ParsingError("PDF has zero pages.", context={"sha256": artifact.sha256})

            text_blocks: list[TextBlock] = []
            page_markdowns: list[str] = []

            for idx in range(page_count):
                page = doc[idx]
                try:
                    page_w, page_h = page.get_size()
                    textpage = page.get_textpage()
                    try:
                        full_text = (textpage.get_text_bounded() or "").strip()
                        rect_count = textpage.count_rects()
                        for r_idx in range(rect_count):
                            left, bottom, right, top = textpage.get_rect(r_idx)
                            rect_text = (
                                textpage.get_text_bounded(left, bottom, right, top) or ""
                            ).strip()
                            if not rect_text:
                                continue
                            bbox = _normalize_bbox(left, bottom, right, top, page_w, page_h)
                            text_blocks.append(
                                TextBlock(
                                    page_number=idx + 1,
                                    text=rect_text,
                                    bbox=bbox,
                                    block_type="text",
                                )
                            )
                    finally:
                        textpage.close()
                finally:
                    page.close()

                if full_text:
                    page_markdowns.append(f"## Page {idx + 1}\n\n{full_text}")
                else:
                    page_markdowns.append(f"## Page {idx + 1}\n")
        finally:
            doc.close()

        # Table extraction is delegated to Docling for complex layouts; fast path emits none.
        tables: tuple[TableBlock, ...] = ()
        return ParsedDocument(
            artifact_sha256=artifact.sha256,
            parser_name=self.name,
            parser_version=self.version,
            page_count=page_count,
            markdown="\n\n".join(page_markdowns),
            text_blocks=tuple(text_blocks),
            tables=tables,
        )
