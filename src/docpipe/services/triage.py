"""Deterministic, config-driven document triage router."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import Field

from docpipe.domain.models import FrozenModel, ModelTier
from docpipe.services.preflight import DocumentClass, DocumentProfile


class ParserAdapterName(StrEnum):
    """Logical parser adapter selected by the triage router."""

    PYPDFIUM_FAST = "pypdfium_fast"
    DOCLING = "docling"
    GEMINI_VLM_DIRECT = "gemini_vlm_direct"


class ChunkingStrategy(StrEnum):
    """Chunking strategy for downstream LLM extraction."""

    SINGLE_CALL = "single_call"
    PAGE_WINDOW_OVERLAP = "page_window_overlap"


class RouteRule(FrozenModel):
    """Configurable routing rule mapped to a DocumentClass."""

    parser: ParserAdapterName
    model_tier: ModelTier
    chunking: ChunkingStrategy = ChunkingStrategy.SINGLE_CALL
    enable_deskew: bool = False


class TriageConfig(FrozenModel):
    """YAML/JSON-loadable triage policy allowing rule tuning without code edits."""

    multipage_chunk_threshold: int = Field(default=8, ge=1)
    rules: dict[DocumentClass, RouteRule] = Field(
        default_factory=lambda: {
            DocumentClass.DIGITAL_SIMPLE: RouteRule(
                parser=ParserAdapterName.PYPDFIUM_FAST,
                model_tier=ModelTier.TIER_1,
                chunking=ChunkingStrategy.SINGLE_CALL,
            ),
            DocumentClass.DIGITAL_COMPLEX_TABLE: RouteRule(
                parser=ParserAdapterName.DOCLING,
                model_tier=ModelTier.TIER_2,
                chunking=ChunkingStrategy.PAGE_WINDOW_OVERLAP,
            ),
            DocumentClass.SCANNED_CLEAN: RouteRule(
                parser=ParserAdapterName.DOCLING,
                model_tier=ModelTier.TIER_1,
                enable_deskew=True,
            ),
            DocumentClass.SCANNED_DEGRADED: RouteRule(
                parser=ParserAdapterName.GEMINI_VLM_DIRECT,
                model_tier=ModelTier.TIER_2,
                enable_deskew=True,
            ),
            DocumentClass.HANDWRITTEN_SUSPECTED: RouteRule(
                parser=ParserAdapterName.GEMINI_VLM_DIRECT,
                model_tier=ModelTier.TIER_2,
                enable_deskew=True,
            ),
            DocumentClass.MULTI_FORMAT_OFFICE: RouteRule(
                parser=ParserAdapterName.DOCLING,
                model_tier=ModelTier.TIER_1,
            ),
        }
    )


class PageRoute(FrozenModel):
    """Per-page routing assignment supporting mixed digital + scan PDFs."""

    page_number: int = Field(ge=1)
    page_class: DocumentClass
    parser: ParserAdapterName
    enable_deskew: bool


class RoutingPlan(FrozenModel):
    """Auditable routing plan emitted for a profiled document."""

    document_class: DocumentClass
    parser: ParserAdapterName
    model_tier: ModelTier
    chunking: ChunkingStrategy
    enable_deskew: bool
    page_routes: tuple[PageRoute, ...]
    reason_codes: tuple[str, ...]


def load_triage_config(config_path: Path) -> TriageConfig:
    """Load and validate a YAML triage policy file."""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    return TriageConfig.model_validate(raw)


class TriageRouter:
    """Cost-aware deterministic router mapping DocumentProfile -> RoutingPlan."""

    def __init__(self, config: TriageConfig | None = None) -> None:
        self._config = config or TriageConfig()

    def route(self, profile: DocumentProfile) -> RoutingPlan:
        """Compute an auditable ``RoutingPlan`` including per-page routes."""
        rule = self._config.rules[profile.document_class]
        reason_codes: list[str] = [f"DOC_CLASS:{profile.document_class.value}"]

        page_routes: list[PageRoute] = []
        for page in profile.pages:
            p_rule = self._config.rules[page.page_class]
            page_routes.append(
                PageRoute(
                    page_number=page.page_number,
                    page_class=page.page_class,
                    parser=p_rule.parser,
                    enable_deskew=p_rule.enable_deskew,
                )
            )

        if profile.is_mixed_digital_and_scan:
            reason_codes.append("MIXED_DIGITAL_AND_SCAN")
        if profile.has_complex_tables:
            reason_codes.append("COMPLEX_TABLES_DETECTED")

        chunking = rule.chunking
        if profile.page_count > self._config.multipage_chunk_threshold:
            chunking = ChunkingStrategy.PAGE_WINDOW_OVERLAP
            reason_codes.append("PAGE_COUNT_CHUNKING")

        return RoutingPlan(
            document_class=profile.document_class,
            parser=rule.parser,
            model_tier=rule.model_tier,
            chunking=chunking,
            enable_deskew=rule.enable_deskew,
            page_routes=tuple(page_routes),
            reason_codes=tuple(reason_codes),
        )
