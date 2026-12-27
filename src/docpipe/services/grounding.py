"""Anti-hallucination evidence grounding linking extracted values to source blocks."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from typing import Final

from pydantic import BaseModel

from docpipe.domain.models import (
    EvidenceSpan,
    FieldMetadata,
    GroundingStatus,
    ParsedDocument,
)
from docpipe.domain.schemas.financial_statement_v1 import FinancialStatementV1
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1

_NUMBER_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"-?\d[\d.,]*")
_WS_RE: Final[re.Pattern[str]] = re.compile(r"\s+")


def _normalize_text(value: str) -> str:
    return _WS_RE.sub(" ", value.strip()).lower()


def _parse_locale_decimal(token: str) -> Decimal | None:
    """Parse US (1,234.56) or EU (1.234,56) numeric tokens into exact Decimal."""
    cleaned = token.strip()
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            # EU format: 1.234,56
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            # US format: 1,234.56
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        # Treat single comma with 1-2 trailing digits as decimal separator; else thousands.
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) in {1, 2}:
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    try:
        dec = Decimal(cleaned)
    except InvalidOperation:
        return None
    return dec if dec.is_finite() else None


def _extract_numeric_tokens(text: str) -> list[tuple[str, Decimal]]:
    results: list[tuple[str, Decimal]] = []
    for match in _NUMBER_TOKEN_RE.finditer(text):
        raw = match.group(0).rstrip(".,")
        parsed = _parse_locale_decimal(raw)
        if parsed is not None:
            results.append((raw, parsed))
    return results


def _iter_source_candidates(parsed: ParsedDocument) -> list[tuple[int, str, EvidenceSpan]]:
    """Collect searchable source blocks with precomputed page/bbox citations."""
    candidates: list[tuple[int, str, EvidenceSpan]] = []
    if parsed.text_blocks:
        for block in parsed.text_blocks:
            span = EvidenceSpan(
                page_number=block.page_number,
                bbox=block.bbox,
                matched_text=block.text,
                match_method="block",
                match_score=1.0,
            )
            candidates.append((block.page_number, block.text, span))
    elif parsed.markdown.strip():
        for idx, line in enumerate(parsed.markdown.splitlines(), start=1):
            text = line.strip()
            if not text:
                continue
            span = EvidenceSpan(
                page_number=1,
                bbox=None,
                matched_text=text,
                match_method="markdown_line",
                match_score=1.0,
            )
            candidates.append((1, text, span))
            _ = idx
    return candidates


def _ground_text_field(
    field_path: str,
    target_value: str,
    candidates: list[tuple[int, str, EvidenceSpan]],
    *,
    fuzzy_threshold: float,
    visual_only: bool,
) -> FieldMetadata:
    if visual_only or not candidates:
        return FieldMetadata(
            field_path=field_path,
            grounding_status=GroundingStatus.VISUAL_ONLY_UNVERIFIED,
            confidence=0.60,
            evidence=None,
        )

    norm_target = _normalize_text(target_value)
    if not norm_target:
        return FieldMetadata(
            field_path=field_path,
            grounding_status=GroundingStatus.UNGROUNDED,
            confidence=0.0,
            evidence=None,
        )

    # 1. Exact substring match (case- and whitespace-normalized)
    for page_num, raw_text, base_span in candidates:
        norm_source = _normalize_text(raw_text)
        if norm_target in norm_source:
            status = (
                GroundingStatus.EXACT
                if target_value.strip() in raw_text
                else GroundingStatus.NORMALIZED_EXACT
            )
            return FieldMetadata(
                field_path=field_path,
                grounding_status=status,
                confidence=1.0 if status == GroundingStatus.EXACT else 0.97,
                evidence=EvidenceSpan(
                    page_number=page_num,
                    bbox=base_span.bbox,
                    matched_text=raw_text[:200],
                    match_method="exact" if status == GroundingStatus.EXACT else "normalized_exact",
                    match_score=1.0,
                ),
            )

    # 2. Fuzzy text match ONLY for non-numeric descriptive/string fields
    best_ratio = 0.0
    best_span: EvidenceSpan | None = None
    for page_num, raw_text, base_span in candidates:
        norm_source = _normalize_text(raw_text)
        ratio = SequenceMatcher(None, norm_target, norm_source).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_span = EvidenceSpan(
                page_number=page_num,
                bbox=base_span.bbox,
                matched_text=raw_text[:200],
                match_method="fuzzy_text",
                match_score=round(ratio, 4),
            )

    if best_ratio >= fuzzy_threshold and best_span is not None:
        return FieldMetadata(
            field_path=field_path,
            grounding_status=GroundingStatus.FUZZY_HIGH,
            confidence=round(best_ratio, 4),
            evidence=best_span,
        )

    return FieldMetadata(
        field_path=field_path,
        grounding_status=GroundingStatus.UNGROUNDED,
        confidence=0.0,
        evidence=None,
    )


def _ground_numeric_field(
    field_path: str,
    target_decimal: Decimal,
    candidates: list[tuple[int, str, EvidenceSpan]],
    *,
    visual_only: bool,
) -> FieldMetadata:
    """Strictly exact canonical numeric grounding — fuzzy matching digits is forbidden."""
    if visual_only or not candidates:
        return FieldMetadata(
            field_path=field_path,
            grounding_status=GroundingStatus.VISUAL_ONLY_UNVERIFIED,
            confidence=0.60,
            evidence=None,
        )

    for page_num, raw_text, base_span in candidates:
        for raw_token, parsed_dec in _extract_numeric_tokens(raw_text):
            if parsed_dec == target_decimal:
                return FieldMetadata(
                    field_path=field_path,
                    grounding_status=GroundingStatus.NORMALIZED_EXACT,
                    confidence=1.0,
                    evidence=EvidenceSpan(
                        page_number=page_num,
                        bbox=base_span.bbox,
                        matched_text=raw_token,
                        match_method="exact_numeric",
                        match_score=1.0,
                    ),
                )

    return FieldMetadata(
        field_path=field_path,
        grounding_status=GroundingStatus.UNGROUNDED,
        confidence=0.0,
        evidence=None,
    )


class GroundingService:
    """Links extracted critical fields back to ``ParsedDocument`` source evidence."""

    def __init__(self, *, text_fuzzy_threshold: float = 0.85) -> None:
        self._text_fuzzy_threshold = text_fuzzy_threshold

    def ground(
        self,
        document: BaseModel,
        parsed: ParsedDocument,
        *,
        visual_only: bool = False,
    ) -> tuple[FieldMetadata, ...]:
        """Ground critical fields of ``document`` against ``parsed``."""
        candidates = _iter_source_candidates(parsed)
        results: list[FieldMetadata] = []

        if isinstance(document, InvoiceDocumentV1):
            results.append(
                _ground_text_field(
                    "document_number",
                    document.document_number,
                    candidates,
                    fuzzy_threshold=0.95,
                    visual_only=visual_only,
                )
            )
            results.append(
                _ground_text_field(
                    "vendor_name",
                    document.vendor_name,
                    candidates,
                    fuzzy_threshold=self._text_fuzzy_threshold,
                    visual_only=visual_only,
                )
            )
            results.append(
                _ground_numeric_field(
                    "subtotal",
                    document.subtotal.amount,
                    candidates,
                    visual_only=visual_only,
                )
            )
            results.append(
                _ground_numeric_field(
                    "tax_total",
                    document.tax_total.amount,
                    candidates,
                    visual_only=visual_only,
                )
            )
            results.append(
                _ground_numeric_field(
                    "grand_total",
                    document.grand_total.amount,
                    candidates,
                    visual_only=visual_only,
                )
            )
        elif isinstance(document, FinancialStatementV1):
            results.append(
                _ground_text_field(
                    "entity_name",
                    document.entity_name,
                    candidates,
                    fuzzy_threshold=self._text_fuzzy_threshold,
                    visual_only=visual_only,
                )
            )
            if document.total_assets is not None:
                results.append(
                    _ground_numeric_field(
                        "total_assets",
                        document.total_assets.amount,
                        candidates,
                        visual_only=visual_only,
                    )
                )
            if document.total_liabilities is not None:
                results.append(
                    _ground_numeric_field(
                        "total_liabilities",
                        document.total_liabilities.amount,
                        candidates,
                        visual_only=visual_only,
                    )
                )
            if document.total_equity is not None:
                results.append(
                    _ground_numeric_field(
                        "total_equity",
                        document.total_equity.amount,
                        candidates,
                        visual_only=visual_only,
                    )
                )

        return tuple(results)
