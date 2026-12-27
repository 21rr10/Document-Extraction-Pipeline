"""End-to-end integration tests for PipelineRunner, idempotency, poison-pill isolation, and CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel
from typer.testing import CliRunner

from docpipe.adapters.parsers.pypdfium_fast import PyPdfiumFastParser
from docpipe.adapters.persistence.sqlite_repo import SqliteAuditLog, SqliteDocumentRepository
from docpipe.adapters.storage.local_fs import LocalFsArtifactStore
from docpipe.cli.main import app
from docpipe.domain.models import ExtractionAttempt, ExtractionInput, ModelTier
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1
from docpipe.domain.states import DocumentState
from docpipe.orchestration.runner import PipelineRunner
from docpipe.services.confidence import ConfidenceScorer
from docpipe.services.extraction import ExtractionService
from docpipe.services.grounding import GroundingService
from docpipe.services.ingestion import IngestionService
from docpipe.services.preflight import PreFlightService
from docpipe.services.retry_policy import SelfHealingRetryRunner
from docpipe.services.triage import ParserAdapterName, TriageRouter
from docpipe.services.validation import ValidationService

SchemaT = TypeVar("SchemaT", bound=BaseModel)

INV_01_PDF = Path("datasets/fixtures/digital_invoice/inv_01.pdf")
INV_01_ANN = Path("datasets/annotations/inv_01.json")
INV_02_PDF = Path("datasets/fixtures/digital_invoice/inv_02.pdf")
ADV_ZERO_PDF = Path("datasets/fixtures/adversarial/adv_zero_byte.pdf")


class _AnnotationBackedExtractor:
    """Deterministic extractor returning ground-truth JSON (optionally crashing)."""

    def __init__(self, *, fail_on_substring: str | None = None) -> None:
        self._fail_on = fail_on_substring

    def extract(
        self,
        input_bundle: ExtractionInput,
        schema: type[SchemaT],
        model_tier: ModelTier,
        *,
        attempt_number: int = 1,
    ) -> ExtractionAttempt[SchemaT]:
        if self._fail_on and self._fail_on in input_bundle.markdown_text:
            raise RuntimeError("Simulated poison-pill provider crash")

        raw = INV_01_ANN.read_text(encoding="utf-8")
        parsed = schema.model_validate_json(raw)
        return ExtractionAttempt[SchemaT](
            attempt_number=attempt_number,
            model_tier=model_tier,
            model_id="gemini-helium",
            prompt_sha256="b" * 64,
            parsed_data=parsed,
            raw_json=raw,
            finish_reason="STOP",
            input_tokens=120,
            output_tokens=60,
            latency_ms=15,
            estimated_cost_usd="0.00",
        )


def _build_runner(
    tmp_path: Path,
    *,
    fail_on_substring: str | None = None,
) -> tuple[PipelineRunner, Path, SqliteDocumentRepository, SqliteAuditLog]:
    db_path = tmp_path / "docpipe.db"
    store = LocalFsArtifactStore(tmp_path / "cas")
    fast_parser = PyPdfiumFastParser(store)
    repo = SqliteDocumentRepository(db_path)
    audit = SqliteAuditLog(db_path)
    validator = ValidationService()

    runner = PipelineRunner(
        ingestion=IngestionService(store),
        preflight=PreFlightService(),
        triage=TriageRouter(),
        parsers={
            ParserAdapterName.PYPDFIUM_FAST: fast_parser,
            ParserAdapterName.DOCLING: fast_parser,
        },
        extraction=ExtractionService(
            _AnnotationBackedExtractor(fail_on_substring=fail_on_substring)
        ),
        retry_runner=SelfHealingRetryRunner(validator, max_retries=1),
        grounding=GroundingService(),
        confidence=ConfidenceScorer(),
        repository=repo,
        audit_log=audit,
    )
    return runner, db_path, repo, audit


def test_end_to_end_idempotency_quarantine_and_cli(tmp_path: Path) -> None:
    runner, db_path, repo, audit = _build_runner(tmp_path)

    # First run on valid synthetic invoice -> AUTO_APPROVED
    res1 = runner.process_file(
        INV_01_PDF,
        InvoiceDocumentV1,
        schema_version="invoice_v1",
        prompt_version="invoice_v1",
    )
    assert res1.state == DocumentState.AUTO_APPROVED
    assert res1.composite_confidence is not None and res1.composite_confidence >= 0.90
    assert res1.provenance_sha256 is not None and len(res1.provenance_sha256) == 64

    trail = audit.list_for_document(res1.document_id)
    assert len(trail) >= 6

    # Second run -> idempotently DEDUPED with zero duplicate rows
    res2 = runner.process_file(
        INV_01_PDF,
        InvoiceDocumentV1,
        schema_version="invoice_v1",
        prompt_version="invoice_v1",
    )
    assert res2.state == DocumentState.DEDUPED
    assert res2.skipped_as_duplicate is True
    assert res2.document_id == res1.document_id

    # Adversarial zero-byte file -> QUARANTINED; re-run -> DEDUPED
    q1 = runner.process_file(
        ADV_ZERO_PDF,
        InvoiceDocumentV1,
        schema_version="invoice_v1",
        prompt_version="invoice_v1",
    )
    assert q1.state == DocumentState.QUARANTINED
    assert q1.error_code == "EMPTY_FILE"
    q2 = runner.process_file(
        ADV_ZERO_PDF,
        InvoiceDocumentV1,
        schema_version="invoice_v1",
        prompt_version="invoice_v1",
    )
    assert q2.state == DocumentState.DEDUPED

    assert repo.count_by_state() == {"AUTO_APPROVED": 1, "QUARANTINED": 1}

    # Exercise CLI commands against the real SQLite database
    cli = CliRunner()
    status_res = cli.invoke(app, ["status", "--db", str(db_path)])
    assert status_res.exit_code == 0
    assert json.loads(status_res.output) == {"AUTO_APPROVED": 1, "QUARANTINED": 1}

    stats_res = cli.invoke(app, ["stats", "--db", str(db_path)])
    assert stats_res.exit_code == 0
    stats_data = json.loads(stats_res.output)
    assert stats_data["total_runs"] == 2
    assert stats_data["auto_approved_count"] == 1

    out_json = tmp_path / "export.json"
    exp_res = cli.invoke(app, ["export", "--db", str(db_path), "--output", str(out_json)])
    assert exp_res.exit_code == 0
    assert len(json.loads(out_json.read_text(encoding="utf-8"))) == 2

    backup_db = tmp_path / "backup.db"
    assert (
        cli.invoke(
            app, ["db", "backup", "--source", str(db_path), "--target", str(backup_db)]
        ).exit_code
        == 0
    )
    assert cli.invoke(app, ["db", "verify", "--db", str(backup_db)]).exit_code == 0


def test_poison_pill_isolated_in_batch(tmp_path: Path) -> None:
    inv2_num = json.loads(Path("datasets/annotations/inv_02.json").read_text(encoding="utf-8"))[
        "document_number"
    ]
    runner, _, _, _ = _build_runner(tmp_path, fail_on_substring=inv2_num)

    summary = runner.process_batch(
        [INV_01_PDF, INV_02_PDF, ADV_ZERO_PDF],
        InvoiceDocumentV1,
        schema_version="invoice_v1",
        prompt_version="invoice_v1",
    )
    assert summary.total == 3
    assert summary.dead_letter_count == 1
    assert summary.exit_code == 2
    states = [r.state for r in summary.results]
    assert states == [
        DocumentState.AUTO_APPROVED,
        DocumentState.DEAD_LETTER,
        DocumentState.QUARANTINED,
    ]
