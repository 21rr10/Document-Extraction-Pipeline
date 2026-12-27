"""Durable end-to-end document pipeline orchestrator with idempotency and audit trail."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from docpipe import __version__
from docpipe.adapters.persistence.sqlite_repo import SqliteAuditLog, SqliteDocumentRepository
from docpipe.domain.errors import DocPipeError
from docpipe.domain.models import AuditEvent, ModelTier, ParseOptions
from docpipe.domain.provenance import (
    compute_ir_sha256,
    compute_provenance_sha256,
    compute_validation_sha256,
    sha256_text,
)
from docpipe.domain.states import DocumentState
from docpipe.ports.parser import DocumentParserPort
from docpipe.services.confidence import ConfidenceScorer
from docpipe.services.extraction import ExtractionBundle, ExtractionMode, ExtractionService
from docpipe.services.grounding import GroundingService
from docpipe.services.ingestion import IngestionService
from docpipe.services.preflight import PreFlightService
from docpipe.services.retry_policy import SelfHealingRetryRunner
from docpipe.services.triage import ParserAdapterName, TriageRouter

SchemaT = TypeVar("SchemaT", bound=BaseModel)


def build_idempotency_key(
    *,
    doc_sha256: str,
    schema_version: str,
    prompt_version: str,
    pipeline_version: str = __version__,
) -> str:
    """Compute deterministic idempotency key for a document processing run."""
    raw = f"{doc_sha256}|{schema_version}|{pipeline_version}|{prompt_version}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class DocumentRunResult:
    """Outcome summary returned for one processed document."""

    document_id: str
    artifact_sha256: str
    state: DocumentState
    skipped_as_duplicate: bool = False
    composite_confidence: float | None = None
    provenance_sha256: str | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class BatchRunSummary:
    """Aggregated outcome of processing a batch of document paths."""

    total: int
    results: tuple[DocumentRunResult, ...]

    @property
    def dead_letter_count(self) -> int:
        return sum(1 for r in self.results if r.state == DocumentState.DEAD_LETTER)

    @property
    def exit_code(self) -> int:
        """Return 0 when clean/routed, 2 when partial DEAD_LETTER items occurred."""
        return 2 if self.dead_letter_count > 0 else 0


class PipelineRunner:
    """Coordinates all pipeline stages via injected ports with checkpointed state transitions."""

    def __init__(
        self,
        *,
        ingestion: IngestionService,
        preflight: PreFlightService,
        triage: TriageRouter,
        parsers: dict[ParserAdapterName, DocumentParserPort],
        extraction: ExtractionService,
        retry_runner: SelfHealingRetryRunner,
        grounding: GroundingService,
        confidence: ConfidenceScorer,
        repository: SqliteDocumentRepository,
        audit_log: SqliteAuditLog,
    ) -> None:
        self._ingestion = ingestion
        self._preflight = preflight
        self._triage = triage
        self._parsers = parsers
        self._extraction = extraction
        self._retry_runner = retry_runner
        self._grounding = grounding
        self._confidence = confidence
        self._repo = repository
        self._audit = audit_log

    def _audit_transition(
        self,
        document_id: str,
        previous: DocumentState | None,
        target: DocumentState,
        *,
        action: str = "state_transition",
        details_json: str = "{}",
    ) -> None:
        self._audit.append(
            AuditEvent(
                event_id=f"evt_{uuid.uuid4().hex[:16]}",
                document_id=document_id,
                actor="pipeline_runner",
                action=action,
                previous_state=previous,
                new_state=target,
                details_json=details_json,
            )
        )

    def process_file(
        self,
        path: Path,
        schema: type[SchemaT],
        *,
        schema_version: str,
        prompt_version: str,
        force: bool = False,
    ) -> DocumentRunResult:
        """Run one file end-to-end with strict idempotency and fault isolation."""
        intake = self._ingestion.ingest_file(path)
        idem_key = build_idempotency_key(
            doc_sha256=intake.sha256,
            schema_version=schema_version,
            prompt_version=prompt_version,
        )
        if force:
            idem_key = f"{idem_key}_{uuid.uuid4().hex[:8]}"

        if intake.state == DocumentState.QUARANTINED:
            existing = self._repo.get_by_idempotency_key(idem_key)
            if existing is not None:
                return DocumentRunResult(
                    document_id=existing,
                    artifact_sha256=intake.sha256,
                    state=DocumentState.DEDUPED,
                    skipped_as_duplicate=True,
                )
            doc_id = f"doc_{uuid.uuid4().hex[:12]}"
            self._repo.create_run(
                doc_id,
                intake.sha256,
                idem_key,
                schema_version,
                initial_state=DocumentState.RECEIVED,
            )
            self._repo.transition(doc_id, DocumentState.RECEIVED, DocumentState.QUARANTINED)
            self._audit_transition(
                doc_id,
                DocumentState.RECEIVED,
                DocumentState.QUARANTINED,
                action="quarantined",
            )
            return DocumentRunResult(
                document_id=doc_id,
                artifact_sha256=intake.sha256,
                state=DocumentState.QUARANTINED,
                error_code=intake.reason_code,
            )

        existing = self._repo.get_by_idempotency_key(idem_key)
        if existing is not None:
            return DocumentRunResult(
                document_id=existing,
                artifact_sha256=intake.sha256,
                state=DocumentState.DEDUPED,
                skipped_as_duplicate=True,
            )

        assert intake.artifact is not None
        doc_id = f"doc_{uuid.uuid4().hex[:12]}"
        self._repo.create_run(
            doc_id,
            intake.sha256,
            idem_key,
            schema_version,
            initial_state=DocumentState.RECEIVED,
        )
        current_state = DocumentState.RECEIVED
        self._audit_transition(doc_id, None, current_state, action="received")

        try:
            self._repo.transition(doc_id, current_state, DocumentState.PREFLIGHT)
            self._audit_transition(doc_id, current_state, DocumentState.PREFLIGHT)
            current_state = DocumentState.PREFLIGHT

            raw_bytes = path.read_bytes()
            profile = self._preflight.profile_bytes(raw_bytes, intake.artifact.mime_type)
            plan = self._triage.route(profile)

            parser = self._parsers.get(plan.parser) or next(iter(self._parsers.values()))
            parsed = parser.parse(intake.artifact, ParseOptions(enable_ocr=True))
            self._repo.transition(doc_id, current_state, DocumentState.PARSED)
            self._audit_transition(doc_id, current_state, DocumentState.PARSED)
            current_state = DocumentState.PARSED

            visual_only = plan.parser == ParserAdapterName.GEMINI_VLM_DIRECT
            mode = ExtractionMode.IMAGE_ONLY if visual_only else ExtractionMode.TEXT_IR_ONLY

            self._repo.transition(doc_id, current_state, DocumentState.EXTRACTING)
            self._audit_transition(doc_id, current_state, DocumentState.EXTRACTING)
            current_state = DocumentState.EXTRACTING

            def _extract_once(
                tier: ModelTier,
                feedback: tuple[str, ...],
                attempt_idx: int,
            ) -> ExtractionBundle:
                return self._extraction.extract(
                    parsed,
                    schema,
                    tier,
                    prompt_version=prompt_version,
                    mode=mode,
                    retry_feedback=feedback,
                    attempt_number=attempt_idx,
                )

            retry_outcome = self._retry_runner.run(_extract_once, initial_tier=plan.model_tier)
            self._repo.transition(doc_id, current_state, DocumentState.VALIDATING)
            self._audit_transition(doc_id, current_state, DocumentState.VALIDATING)
            current_state = DocumentState.VALIDATING

            final_data = retry_outcome.final_bundle.data
            final_report = retry_outcome.final_report
            field_meta = self._grounding.ground(final_data, parsed, visual_only=visual_only)

            self._repo.transition(doc_id, current_state, DocumentState.GROUNDING)
            self._audit_transition(doc_id, current_state, DocumentState.GROUNDING)
            current_state = DocumentState.GROUNDING

            conf_report = self._confidence.score(
                validation_report=final_report,
                field_metadata=field_meta,
                attempt_count=len(retry_outcome.history),
            )
            result_json = final_data.model_dump_json()
            attempts = retry_outcome.final_bundle.attempts
            prompt_sha = attempts[-1].prompt_sha256 if attempts else sha256_text(prompt_version)
            model_id = attempts[-1].model_id if attempts else "unknown"
            prov_sha = compute_provenance_sha256(
                raw_artifact_sha256=intake.sha256,
                ir_sha256=compute_ir_sha256(parsed),
                prompt_sha256=prompt_sha,
                model_id=model_id,
                output_json_sha256=sha256_text(result_json),
                validation_sha256=compute_validation_sha256(final_report.issues),
            )

            self._repo.save_outcome(
                document_id=doc_id,
                result_json=result_json,
                composite_confidence=conf_report.composite_confidence,
                provenance_sha256=prov_sha,
                validation_issues=final_report.issues,
                field_metadata=field_meta,
            )

            target_state = conf_report.recommended_state
            self._repo.transition(doc_id, current_state, target_state)
            self._audit_transition(doc_id, current_state, target_state, action="completed")
            return DocumentRunResult(
                document_id=doc_id,
                artifact_sha256=intake.sha256,
                state=target_state,
                composite_confidence=conf_report.composite_confidence,
                provenance_sha256=prov_sha,
            )
        except DocPipeError as exc:
            self._repo.transition(doc_id, current_state, DocumentState.DEAD_LETTER)
            self._audit_transition(
                doc_id, current_state, DocumentState.DEAD_LETTER, action="failed"
            )
            return DocumentRunResult(
                document_id=doc_id,
                artifact_sha256=intake.sha256,
                state=DocumentState.DEAD_LETTER,
                error_code=exc.error_code,
                error_message=exc.message,
            )
        except Exception as exc:  # noqa: BLE001 — isolate poison-pill documents in batch
            self._repo.transition(doc_id, current_state, DocumentState.DEAD_LETTER)
            self._audit_transition(
                doc_id, current_state, DocumentState.DEAD_LETTER, action="failed"
            )
            return DocumentRunResult(
                document_id=doc_id,
                artifact_sha256=intake.sha256,
                state=DocumentState.DEAD_LETTER,
                error_code="UNEXPECTED_ERROR",
                error_message=str(exc),
            )

    def process_batch(
        self,
        paths: list[Path],
        schema: type[SchemaT],
        *,
        schema_version: str,
        prompt_version: str,
        force: bool = False,
    ) -> BatchRunSummary:
        """Process multiple files sequentially with poison-pill fault isolation."""
        results = [
            self.process_file(
                path,
                schema,
                schema_version=schema_version,
                prompt_version=prompt_version,
                force=force,
            )
            for path in paths
        ]
        return BatchRunSummary(total=len(results), results=tuple(results))
