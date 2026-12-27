"""CLI entrypoint for docpipe."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer
from pydantic import BaseModel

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
app.add_typer(schemas_app, name="schemas")
app.add_typer(dataset_app, name="dataset")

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
