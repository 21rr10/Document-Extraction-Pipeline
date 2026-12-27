"""Schema-enforced structured extraction engine with chunking and MAX_TOKENS recovery."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TypeVar, cast

from pydantic import BaseModel

from docpipe.domain.errors import ExtractionError
from docpipe.domain.models import (
    ExtractionAttempt,
    ExtractionInput,
    ModelTier,
    ParsedDocument,
)
from docpipe.domain.schemas.financial_statement_v1 import FinancialStatementV1
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1
from docpipe.ports.extractor import StructuredExtractorPort
from docpipe.services.chunking import (
    PageChunk,
    split_document_into_chunks,
    stitch_invoice_chunks,
    stitch_statement_chunks,
    wrap_untrusted_document_text,
)

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class ExtractionMode(StrEnum):
    """Input modality sent to the structured extractor."""

    TEXT_IR_ONLY = "TEXT_IR_ONLY"
    IMAGE_ONLY = "IMAGE_ONLY"
    HYBRID_IR_PLUS_IMAGES = "HYBRID_IR_PLUS_IMAGES"


@dataclass(frozen=True)
class ExtractionBundle:
    """Merged extraction result paired with attempt telemetry and chunk metadata."""

    data: BaseModel
    attempts: tuple[ExtractionAttempt[BaseModel], ...]
    chunk_count: int
    mode: ExtractionMode


class ExtractionService:
    """Orchestrates input framing, chunking, MAX_TOKENS recursive split, and stitching."""

    def __init__(
        self,
        extractor: StructuredExtractorPort,
        *,
        max_pages_per_chunk: int = 8,
        overlap_pages: int = 1,
        max_split_depth: int = 2,
    ) -> None:
        self._extractor = extractor
        self._max_pages_per_chunk = max_pages_per_chunk
        self._overlap_pages = overlap_pages
        self._max_split_depth = max_split_depth

    def _build_input(
        self,
        *,
        artifact_sha256: str,
        prompt_version: str,
        schema_name: str,
        mode: ExtractionMode,
        markdown_text: str,
        page_image_uris: tuple[str, ...],
        retry_feedback: tuple[str, ...],
    ) -> ExtractionInput:
        framed_text = ""
        images: tuple[str, ...] = ()

        if mode in {ExtractionMode.TEXT_IR_ONLY, ExtractionMode.HYBRID_IR_PLUS_IMAGES}:
            framed_text, _ = wrap_untrusted_document_text(markdown_text)
        if mode in {ExtractionMode.IMAGE_ONLY, ExtractionMode.HYBRID_IR_PLUS_IMAGES}:
            images = page_image_uris

        return ExtractionInput(
            artifact_sha256=artifact_sha256,
            prompt_version=prompt_version,
            schema_name=schema_name,
            markdown_text=framed_text,
            page_image_uris=images,
            retry_feedback=retry_feedback,
        )

    def _extract_chunk_with_split(
        self,
        *,
        parsed: ParsedDocument,
        chunk: PageChunk,
        schema: type[SchemaT],
        model_tier: ModelTier,
        prompt_version: str,
        mode: ExtractionMode,
        page_image_uris: tuple[str, ...],
        retry_feedback: tuple[str, ...],
        depth: int,
        attempt_number: int,
    ) -> tuple[list[SchemaT], list[ExtractionAttempt[SchemaT]]]:
        input_bundle = self._build_input(
            artifact_sha256=parsed.artifact_sha256,
            prompt_version=prompt_version,
            schema_name=schema.__name__,
            mode=mode,
            markdown_text=chunk.markdown_text,
            page_image_uris=page_image_uris,
            retry_feedback=retry_feedback,
        )
        attempt = self._extractor.extract(
            input_bundle,
            schema,
            model_tier,
            attempt_number=attempt_number,
        )

        if attempt.finish_reason.upper() != "MAX_TOKENS":
            return [attempt.parsed_data], [attempt]

        if depth >= self._max_split_depth or len(chunk.page_numbers) <= 1:
            raise ExtractionError(
                f"Output truncated (MAX_TOKENS) and cannot split further at depth={depth}.",
                context={
                    "artifact_sha256": parsed.artifact_sha256,
                    "pages": str(chunk.page_numbers),
                },
            )

        mid = len(chunk.page_numbers) // 2
        left_pages = chunk.page_numbers[:mid]
        right_pages = chunk.page_numbers[mid:]
        left_text, right_text = _split_chunk_text(parsed, chunk, left_pages, right_pages)

        left_data, left_attempts = self._extract_chunk_with_split(
            parsed=parsed,
            chunk=PageChunk(
                chunk_index=chunk.chunk_index,
                page_numbers=left_pages,
                markdown_text=left_text,
            ),
            schema=schema,
            model_tier=model_tier,
            prompt_version=prompt_version,
            mode=mode,
            page_image_uris=page_image_uris,
            retry_feedback=retry_feedback,
            depth=depth + 1,
            attempt_number=attempt_number,
        )
        right_data, right_attempts = self._extract_chunk_with_split(
            parsed=parsed,
            chunk=PageChunk(
                chunk_index=chunk.chunk_index + 1,
                page_numbers=right_pages,
                markdown_text=right_text,
            ),
            schema=schema,
            model_tier=model_tier,
            prompt_version=prompt_version,
            mode=mode,
            page_image_uris=page_image_uris,
            retry_feedback=retry_feedback,
            depth=depth + 1,
            attempt_number=attempt_number,
        )
        return (
            left_data + right_data,
            [attempt, *left_attempts, *right_attempts],
        )

    def extract(
        self,
        parsed: ParsedDocument,
        schema: type[SchemaT],
        model_tier: ModelTier,
        *,
        prompt_version: str,
        mode: ExtractionMode = ExtractionMode.TEXT_IR_ONLY,
        page_image_uris: tuple[str, ...] = (),
        retry_feedback: tuple[str, ...] = (),
        attempt_number: int = 1,
    ) -> ExtractionBundle:
        """Extract structured data across one or more overlapping page chunks."""
        chunks = split_document_into_chunks(
            parsed,
            max_pages_per_chunk=self._max_pages_per_chunk,
            overlap_pages=self._overlap_pages,
        )

        collected_data: list[SchemaT] = []
        collected_attempts: list[ExtractionAttempt[BaseModel]] = []

        for chunk in chunks:
            data_list, attempt_list = self._extract_chunk_with_split(
                parsed=parsed,
                chunk=chunk,
                schema=schema,
                model_tier=model_tier,
                prompt_version=prompt_version,
                mode=mode,
                page_image_uris=page_image_uris,
                retry_feedback=retry_feedback,
                depth=0,
                attempt_number=attempt_number,
            )
            collected_data.extend(data_list)
            collected_attempts.extend(cast(list[ExtractionAttempt[BaseModel]], attempt_list))

        merged: BaseModel
        if issubclass(schema, InvoiceDocumentV1):
            merged = stitch_invoice_chunks(cast(list[InvoiceDocumentV1], collected_data))
        elif issubclass(schema, FinancialStatementV1):
            merged = stitch_statement_chunks(cast(list[FinancialStatementV1], collected_data))
        else:
            merged = collected_data[-1]

        return ExtractionBundle(
            data=merged,
            attempts=tuple(collected_attempts),
            chunk_count=len(chunks),
            mode=mode,
        )


def _split_chunk_text(
    parsed: ParsedDocument,
    chunk: PageChunk,
    left_pages: tuple[int, ...],
    right_pages: tuple[int, ...],
) -> tuple[str, str]:
    """Split markdown text between two page sub-windows."""
    by_page: dict[int, list[str]] = {p: [] for p in chunk.page_numbers}
    for block in parsed.text_blocks:
        if block.page_number in by_page:
            by_page[block.page_number].append(block.text)
    if any(by_page.values()):
        left = "\n\n".join(f"## Page {p}\n\n" + "\n".join(by_page[p]) for p in left_pages)
        right = "\n\n".join(f"## Page {p}\n\n" + "\n".join(by_page[p]) for p in right_pages)
        return left, right
    midpoint = len(chunk.markdown_text) // 2
    return chunk.markdown_text[:midpoint], chunk.markdown_text[midpoint:]
