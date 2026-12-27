"""CLI entrypoint for docpipe."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from pydantic import BaseModel

from docpipe.adapters.persistence.duckdb_analytics import (
    compute_analytics_summary,
    export_runs_parquet_or_json,
)
from docpipe.adapters.persistence.sqlite_repo import (
    SqliteDocumentRepository,
    backup_database,
    verify_database_integrity,
)
from docpipe.domain.schemas.financial_statement_v1 import FinancialStatementV1
from docpipe.domain.schemas.generic_form_v1 import GenericFormV1
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1
from docpipe.eval.dataset_loader import verify_dataset

app = typer.Typer(
    name="docpipe",
    help="Enterprise AI Document Extraction Pipeline CLI.",
    no_args_is_help=True,
)
schemas_app = typer.Typer(help="Inspect and export versioned JSON Schemas.")
dataset_app = typer.Typer(help="Verify golden dataset manifests and integrity.")
db_app = typer.Typer(help="Database backup and integrity commands.")
app.add_typer(schemas_app, name="schemas")
app.add_typer(dataset_app, name="dataset")
app.add_typer(db_app, name="db")

SCHEMA_REGISTRY: dict[str, type[BaseModel]] = {
    "invoice_v1": InvoiceDocumentV1,
    "financial_statement_v1": FinancialStatementV1,
    "generic_form_v1": GenericFormV1,
}


def export_schemas(output_dir: Path) -> list[Path]:
    """Write versioned JSON Schemas for all registered v1 contracts."""
    output_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, model_cls in sorted(SCHEMA_REGISTRY.items()):
        target = output_dir / f"{name}.schema.json"
        payload = json.dumps(model_cls.model_json_schema(), indent=2, sort_keys=True)
        target.write_text(f"{payload}\n", encoding="utf-8")
        written.append(target)
    return written


@schemas_app.command("export")
def schemas_export(
    output_dir: Annotated[
        Path,
        typer.Option("--output-dir", "-o", help="Target directory for JSON Schema files."),
    ] = Path("docs/schemas"),
) -> None:
    """Export versioned JSON Schemas to disk."""
    written = export_schemas(output_dir)
    for path in written:
        typer.echo(f"Exported {path}")


@dataset_app.command("verify")
def dataset_verify(
    manifest: Annotated[
        Path,
        typer.Option("--manifest", "-m", help="Path to dataset manifest.json."),
    ] = Path("datasets/manifest.json"),
) -> None:
    """Verify fixture SHA-256 checksums, PII flags, schemas, and math invariants."""
    report = verify_dataset(manifest)
    typer.echo(
        f"Verified {report.total_entries} entries "
        f"({report.adversarial_count} adversarial) | splits={report.split_counts}"
    )


@app.command("status")
def status(
    db_path: Annotated[
        Path,
        typer.Option("--db", help="Path to SQLite operational database."),
    ] = Path("data/docpipe.db"),
) -> None:
    """Print document run counts grouped by lifecycle state."""
    repo = SqliteDocumentRepository(db_path)
    counts = repo.count_by_state()
    typer.echo(json.dumps(counts, indent=2, sort_keys=True))


@app.command("stats")
def stats(
    db_path: Annotated[
        Path,
        typer.Option("--db", help="Path to SQLite operational database."),
    ] = Path("data/docpipe.db"),
) -> None:
    """Print operational analytics summary (HITL rate, avg confidence, counts)."""
    summary = compute_analytics_summary(db_path)
    typer.echo(
        json.dumps(
            {
                "total_runs": summary.total_runs,
                "auto_approved_count": summary.auto_approved_count,
                "hitl_count": summary.hitl_count,
                "quarantined_count": summary.quarantined_count,
                "dead_letter_count": summary.dead_letter_count,
                "hitl_escalation_rate": summary.hitl_escalation_rate,
                "avg_confidence": summary.avg_confidence,
            },
            indent=2,
            sort_keys=True,
        )
    )


@app.command("export")
def export_runs(
    output: Annotated[
        Path,
        typer.Option("--output", "-o", help="Target .json or .parquet output path."),
    ],
    db_path: Annotated[
        Path,
        typer.Option("--db", help="Path to SQLite operational database."),
    ] = Path("data/docpipe.db"),
) -> None:
    """Export document runs to JSON or Parquet (requires analytics extra)."""
    path = export_runs_parquet_or_json(db_path, output)
    typer.echo(f"Exported runs to {path}")


@db_app.command("backup")
def db_backup(
    source: Annotated[Path, typer.Option("--source", help="Source SQLite DB.")] = Path(
        "data/docpipe.db"
    ),
    target: Annotated[Path, typer.Option("--target", help="Backup destination DB.")] = Path(
        "data/backups/docpipe_backup.db"
    ),
) -> None:
    """Create a crash-safe SQLite Online Backup snapshot."""
    written = backup_database(source, target)
    typer.echo(f"Backup written to {written}")


@db_app.command("verify")
def db_verify(
    db_path: Annotated[Path, typer.Option("--db", help="SQLite DB to check.")] = Path(
        "data/docpipe.db"
    ),
) -> None:
    """Run PRAGMA integrity_check on the SQLite database."""
    ok = verify_database_integrity(db_path)
    if not ok:
        typer.echo("Integrity check FAILED", err=True)
        raise typer.Exit(code=1)
    typer.echo("Integrity check OK")
