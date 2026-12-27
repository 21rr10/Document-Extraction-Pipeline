"""Unit tests for golden dataset verification, determinism, and loader filtering."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from docpipe.cli.main import app
from docpipe.domain.errors import DatasetIntegrityError
from docpipe.eval.dataset_loader import (
    DatasetSplit,
    compute_sha256,
    load_entries,
    load_manifest,
    verify_dataset,
)

REPO_MANIFEST = Path("datasets/manifest.json")


def test_repo_manifest_verifies_and_filters() -> None:
    report = verify_dataset(REPO_MANIFEST)
    assert report.total_entries == 70
    assert report.adversarial_count == 10
    assert report.split_counts == {"dev": 35, "val": 20, "holdout": 15}

    non_adv = load_entries(REPO_MANIFEST, include_adversarial=False)
    assert len(non_adv) == 60
    dev_non_adv = load_entries(REPO_MANIFEST, split=DatasetSplit.DEV, include_adversarial=False)
    assert all(e.split == DatasetSplit.DEV and not e.is_adversarial for e in dev_non_adv)
    assert len(dev_non_adv) > 0

    runner = CliRunner()
    result = runner.invoke(app, ["dataset", "verify", "--manifest", str(REPO_MANIFEST)])
    assert result.exit_code == 0
    assert "Verified 70 entries" in result.output


def test_manifest_error_paths(tmp_path: Path) -> None:
    with pytest.raises(DatasetIntegrityError, match="not found"):
        load_manifest(tmp_path / "missing.json")

    bad_manifest = tmp_path / "bad.json"
    bad_manifest.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(DatasetIntegrityError, match="Invalid dataset manifest"):
        load_manifest(bad_manifest)


def _write_minimal_fixture(base: Path) -> tuple[Path, Path, dict[str, object]]:
    fixture = base / "doc.pdf"
    fixture.write_bytes(b"%PDF-1.7\n%%EOF\n")
    ann = base / "doc.json"
    inv_payload: dict[str, object] = {
        "schema_version": "invoice_v1",
        "document_kind": "INVOICE",
        "document_number": "INV-1",
        "vendor_name": "Acme",
        "issue_date": "2026-01-01",
        "currency": "USD",
        "line_items": [
            {
                "line_number": 1,
                "description": "Item",
                "quantity": "1",
                "unit_price": {"amount": "10.00", "currency": "USD"},
                "line_total": {"amount": "10.00", "currency": "USD"},
            }
        ],
        "subtotal": {"amount": "10.00", "currency": "USD"},
        "tax_total": {"amount": "1.00", "currency": "USD"},
        "grand_total": {"amount": "11.00", "currency": "USD"},
    }
    ann.write_text(json.dumps(inv_payload), encoding="utf-8")
    entry: dict[str, object] = {
        "doc_id": "d1",
        "file_path": "doc.pdf",
        "file_sha256": compute_sha256(fixture),
        "annotation_path": "doc.json",
        "annotation_sha256": compute_sha256(ann),
        "schema_name": "invoice_v1",
        "expected_route": "DIGITAL_SIMPLE",
        "split": "dev",
        "category": "digital_invoice",
        "is_adversarial": False,
        "math_valid": True,
        "pii_free": True,
    }
    return fixture, ann, entry


def test_integrity_failures_detected(tmp_path: Path) -> None:
    fixture, ann, entry = _write_minimal_fixture(tmp_path)
    manifest_path = tmp_path / "manifest.json"

    def _save(entries: list[dict[str, object]]) -> None:
        manifest_path.write_text(
            json.dumps({"manifest_version": "1.0.0", "generator_seed": 1, "entries": entries}),
            encoding="utf-8",
        )

    # Duplicate doc_id
    _save([entry, dict(entry)])
    with pytest.raises(DatasetIntegrityError, match="Duplicate doc_id"):
        verify_dataset(manifest_path)

    # PII flag violation
    _save([{**entry, "pii_free": False}])
    with pytest.raises(DatasetIntegrityError, match="pii_free"):
        verify_dataset(manifest_path)

    # Missing annotation on non-adversarial
    _save([{**entry, "annotation_path": None, "annotation_sha256": None}])
    with pytest.raises(DatasetIntegrityError, match="missing annotation_path"):
        verify_dataset(manifest_path)

    # Fixture checksum mismatch
    fixture.write_bytes(b"%PDF-1.7\ntampered\n")
    _save([entry])
    with pytest.raises(DatasetIntegrityError, match="Fixture SHA-256 mismatch"):
        verify_dataset(manifest_path)

    # Restore fixture and tamper annotation checksum
    fixture.write_bytes(b"%PDF-1.7\n%%EOF\n")
    bad_ann = json.loads(ann.read_text(encoding="utf-8"))
    bad_ann["grand_total"]["amount"] = "999.00"
    ann.write_text(json.dumps(bad_ann), encoding="utf-8")
    _save([entry])
    with pytest.raises(DatasetIntegrityError, match="Annotation SHA-256 mismatch"):
        verify_dataset(manifest_path)

    # Update annotation sha -> invoice math mismatch caught
    entry["annotation_sha256"] = compute_sha256(ann)
    _save([entry])
    with pytest.raises(DatasetIntegrityError, match="grand_total"):
        verify_dataset(manifest_path)

    # Line-item sum mismatch caught
    bad_ann["subtotal"]["amount"] = "5.00"
    bad_ann["grand_total"]["amount"] = "6.00"
    ann.write_text(json.dumps(bad_ann), encoding="utf-8")
    entry["annotation_sha256"] = compute_sha256(ann)
    _save([entry])
    with pytest.raises(DatasetIntegrityError, match="line-item sum"):
        verify_dataset(manifest_path)


def test_statement_balance_mismatch_and_unknown_schema(tmp_path: Path) -> None:
    fixture = tmp_path / "stmt.pdf"
    fixture.write_bytes(b"%PDF-1.7\n%%EOF\n")
    ann = tmp_path / "stmt.json"
    stmt_payload = {
        "schema_version": "financial_statement_v1",
        "statement_type": "BALANCE_SHEET",
        "entity_name": "Acme Group",
        "period_end": "2026-09-30",
        "currency": "USD",
        "scale_unit": "THOUSANDS",
        "total_assets": {"amount": "100", "currency": "USD"},
        "total_liabilities": {"amount": "40", "currency": "USD"},
        "total_equity": {"amount": "50", "currency": "USD"},
        "page_count": 2,
    }
    ann.write_text(json.dumps(stmt_payload), encoding="utf-8")
    entry = {
        "doc_id": "s1",
        "file_path": "stmt.pdf",
        "file_sha256": compute_sha256(fixture),
        "annotation_path": "stmt.json",
        "annotation_sha256": compute_sha256(ann),
        "schema_name": "financial_statement_v1",
        "expected_route": "DIGITAL_COMPLEX_TABLE",
        "split": "val",
        "category": "financial_statement",
        "is_adversarial": False,
        "math_valid": True,
        "pii_free": True,
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps({"manifest_version": "1.0.0", "generator_seed": 1, "entries": [entry]}),
        encoding="utf-8",
    )
    with pytest.raises(DatasetIntegrityError, match="Balance sheet mismatch"):
        verify_dataset(manifest_path)

    entry["schema_name"] = "unknown_v99"
    manifest_path.write_text(
        json.dumps({"manifest_version": "1.0.0", "generator_seed": 1, "entries": [entry]}),
        encoding="utf-8",
    )
    with pytest.raises(DatasetIntegrityError, match="Unknown schema_name"):
        verify_dataset(manifest_path)
