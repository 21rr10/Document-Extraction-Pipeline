"""Structured LLM extraction adapter port."""

from __future__ import annotations

from typing import Protocol, TypeVar

from pydantic import BaseModel

from docpipe.domain.models import ExtractionAttempt, ExtractionInput, ModelTier

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class StructuredExtractorPort(Protocol):
    """Port implemented by Gemini Free/Paid tiers or other LLM providers."""

    def extract(
        self,
        input_bundle: ExtractionInput,
        schema: type[SchemaT],
        model_tier: ModelTier,
        *,
        attempt_number: int = 1,
    ) -> ExtractionAttempt[SchemaT]:
        """Extract strictly typed structured data matching ``schema``."""
