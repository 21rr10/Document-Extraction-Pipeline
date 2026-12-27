"""Pre-flight document profiler using pypdfium2 (Apache-2.0)."""

from __future__ import annotations

import io
import re
from enum import StrEnum
from typing import Final

import pypdfium2 as pdfium
from PIL import Image
from pydantic import Field

from docpipe.domain.errors import ParsingError
from docpipe.domain.models import FrozenModel

_TABLE_HINT_WORDS: Final[re.Pattern[str]] = re.compile(
    r"\b(balance\s+sheet|income\s+statement|total\s+assets|total\s+liabilities|"
    r"subtotal|unit\s+price|line\s+total|scale\s*:)\b",
    re.IGNORECASE,
)
_OFFICE_MIMES: Final[frozenset[str]] = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    }
)
_IMAGE_MIMES: Final[frozenset[str]] = frozenset({"image/png", "image/jpeg", "image/tiff"})


class DocumentClass(StrEnum):
    """Pre-flight structural classification driving parser & model routing."""

    DIGITAL_SIMPLE = "DIGITAL_SIMPLE"
    DIGITAL_COMPLEX_TABLE = "DIGITAL_COMPLEX_TABLE"
    SCANNED_CLEAN = "SCANNED_CLEAN"
    SCANNED_DEGRADED = "SCANNED_DEGRADED"
    HANDWRITTEN_SUSPECTED = "HANDWRITTEN_SUSPECTED"
    MULTI_FORMAT_OFFICE = "MULTI_FORMAT_OFFICE"


class PageProfile(FrozenModel):
    """Measured structural signals for a single document page."""

    page_number: int = Field(ge=1)
    width_pt: float = Field(gt=0)
    height_pt: float = Field(gt=0)
    char_count: int = Field(ge=0)
    image_object_count: int = Field(ge=0)
    path_object_count: int = Field(ge=0)
    text_coverage_ratio: float = Field(ge=0.0, le=1.0)
    has_table_hint: bool = False
    is_scanned_like: bool = False
    language_hint: str = "unknown"
    page_class: DocumentClass


class DocumentProfile(FrozenModel):
    """Aggregate pre-flight profile across all pages of a document."""

    mime_type: str = Field(min_length=1)
    page_count: int = Field(ge=1)
    pages: tuple[PageProfile, ...] = Field(min_length=1)
    is_mixed_digital_and_scan: bool = False
    has_complex_tables: bool = False
    document_class: DocumentClass


def _guess_language(text: str) -> str:
    """Lightweight deterministic ASCII/script heuristic for language hint."""
    if not text.strip():
        return "unknown"
    ascii_letters = sum(1 for ch in text if "a" <= ch.lower() <= "z")
    total_alpha = sum(1 for ch in text if ch.isalpha())
    if total_alpha == 0:
        return "numeric"
    return "en" if (ascii_letters / total_alpha) >= 0.85 else "non_ascii"


def _classify_page(
    *,
    char_count: int,
    image_count: int,
    path_count: int,
    table_hint: bool,
    page_count: int,
    min_digital_chars: int,
    complex_table_path_threshold: int,
) -> DocumentClass:
    if char_count < min_digital_chars and image_count > 0:
        return DocumentClass.SCANNED_DEGRADED
    if char_count < min_digital_chars:
        return DocumentClass.SCANNED_CLEAN
    if page_count >= 2 or (table_hint and path_count >= complex_table_path_threshold):
        return DocumentClass.DIGITAL_COMPLEX_TABLE
    if table_hint:
        return DocumentClass.DIGITAL_COMPLEX_TABLE
    return DocumentClass.DIGITAL_SIMPLE


class PreFlightService:
    """Fast CPU profiler inspecting PDF/image/Office structure without mutation."""

    def __init__(
        self,
        *,
        min_digital_chars: int = 40,
        complex_table_path_threshold: int = 1,
    ) -> None:
        self._min_digital_chars = min_digital_chars
        self._complex_table_path_threshold = complex_table_path_threshold

    def profile_bytes(self, raw_bytes: bytes, mime_type: str) -> DocumentProfile:
        """Profile document bytes and return an immutable ``DocumentProfile``."""
        if mime_type in _OFFICE_MIMES:
            page = PageProfile(
                page_number=1,
                width_pt=612.0,
                height_pt=792.0,
                char_count=0,
                image_object_count=0,
                path_object_count=0,
                text_coverage_ratio=0.0,
                has_table_hint=False,
                is_scanned_like=False,
                language_hint="unknown",
                page_class=DocumentClass.MULTI_FORMAT_OFFICE,
            )
            return DocumentProfile(
                mime_type=mime_type,
                page_count=1,
                pages=(page,),
                document_class=DocumentClass.MULTI_FORMAT_OFFICE,
            )

        if mime_type in _IMAGE_MIMES:
            return self._profile_raster_image(raw_bytes, mime_type)

        if mime_type == "application/pdf":
            return self._profile_pdf(raw_bytes, mime_type)

        raise ParsingError(
            f"Unsupported MIME type for pre-flight profiling: {mime_type}",
            context={"mime_type": mime_type},
        )

    def _profile_raster_image(self, raw_bytes: bytes, mime_type: str) -> DocumentProfile:
        try:
            with Image.open(io.BytesIO(raw_bytes)) as img:
                width, height = img.size
        except OSError as exc:
            raise ParsingError(f"Failed decoding image for pre-flight: {exc}") from exc

        page = PageProfile(
            page_number=1,
            width_pt=float(width),
            height_pt=float(height),
            char_count=0,
            image_object_count=1,
            path_object_count=0,
            text_coverage_ratio=0.0,
            is_scanned_like=True,
            page_class=DocumentClass.SCANNED_DEGRADED,
        )
        return DocumentProfile(
            mime_type=mime_type,
            page_count=1,
            pages=(page,),
            document_class=DocumentClass.SCANNED_DEGRADED,
        )

    def _profile_pdf(self, raw_bytes: bytes, mime_type: str) -> DocumentProfile:
        try:
            doc = pdfium.PdfDocument(raw_bytes)
        except Exception as exc:
            raise ParsingError(f"Failed opening PDF for pre-flight: {exc}") from exc

        try:
            page_count = len(doc)
            if page_count == 0:
                raise ParsingError("PDF contains zero pages.")

            pages: list[PageProfile] = []
            for idx in range(page_count):
                page = doc[idx]
                try:
                    width_pt, height_pt = page.get_size()
                    textpage = page.get_textpage()
                    try:
                        text = textpage.get_text_bounded() or ""
                    finally:
                        textpage.close()

                    image_count = 0
                    path_count = 0
                    for obj in page.get_objects():
                        obj_type = obj.type
                        if obj_type == pdfium.raw.FPDF_PAGEOBJ_IMAGE:
                            image_count += 1
                        elif obj_type == pdfium.raw.FPDF_PAGEOBJ_PATH:
                            path_count += 1
                finally:
                    page.close()

                char_count = len(text.strip())
                area = max(width_pt * height_pt, 1.0)
                text_ratio = min(1.0, (char_count * 25.0) / area)
                has_table = bool(_TABLE_HINT_WORDS.search(text)) or (
                    path_count >= 4 and char_count >= self._min_digital_chars
                )
                is_scanned_like = char_count < self._min_digital_chars and image_count > 0

                # Heuristic: keep single-page simple invoices DIGITAL_SIMPLE unless multi-page
                # or strong table/statement indicators appear.
                if is_scanned_like:
                    p_class = DocumentClass.SCANNED_DEGRADED
                elif char_count < self._min_digital_chars:
                    p_class = DocumentClass.SCANNED_CLEAN
                elif page_count >= 2 or (
                    "balance sheet" in text.lower() or "total assets" in text.lower()
                ):
                    p_class = DocumentClass.DIGITAL_COMPLEX_TABLE
                else:
                    p_class = DocumentClass.DIGITAL_SIMPLE

                pages.append(
                    PageProfile(
                        page_number=idx + 1,
                        width_pt=float(width_pt),
                        height_pt=float(height_pt),
                        char_count=char_count,
                        image_object_count=image_count,
                        path_object_count=path_count,
                        text_coverage_ratio=round(text_ratio, 4),
                        has_table_hint=has_table,
                        is_scanned_like=is_scanned_like,
                        language_hint=_guess_language(text),
                        page_class=p_class,
                    )
                )
        finally:
            doc.close()

        has_scan = any(p.is_scanned_like for p in pages)
        has_digital = any(
            not p.is_scanned_like and p.char_count >= self._min_digital_chars for p in pages
        )
        is_mixed = has_scan and has_digital
        has_complex = any(p.page_class == DocumentClass.DIGITAL_COMPLEX_TABLE for p in pages)

        if has_scan and not has_digital:
            doc_class = DocumentClass.SCANNED_DEGRADED
        elif is_mixed or has_complex:
            doc_class = DocumentClass.DIGITAL_COMPLEX_TABLE
        elif any(p.page_class == DocumentClass.SCANNED_CLEAN for p in pages):
            doc_class = DocumentClass.SCANNED_CLEAN
        else:
            doc_class = DocumentClass.DIGITAL_SIMPLE

        return DocumentProfile(
            mime_type=mime_type,
            page_count=page_count,
            pages=tuple(pages),
            is_mixed_digital_and_scan=is_mixed,
            has_complex_tables=has_complex,
            document_class=doc_class,
        )
