"""Golden dataset manifest contracts, SHA-256 verification, and loader."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Final

from pydantic import Field, ValidationError

from docpipe.domain.errors import DatasetIntegrityError
from docpipe.domain.models import FrozenModel
from docpipe.domain.schemas.financial_statement_v1 import FinancialStatementV1
from docpipe.domain.schemas.invoice_v1 import InvoiceDocumentV1

HASH_CHUNK_BYTES: Final[int] = 65_536


class DatasetSplit(StrEnum):
    """Stratified evaluation splits."""

    DEV = "dev"
    VAL = "val"
    HOLDOUT = "holdout"


class FixtureCategory(StrEnum):
    """Synthetic fixture classification for stratified coverage."""

    DIGITAL_INVOICE = "digital_invoice"
    MULTIPAGE_INVOICE = "multipage_invoice"
    FINANCIAL_STATEMENT = "financial_statement"
    SCANNED_DEGRADED = "scanned_degraded"
    HANDWRITTEN_OVERLAY = "handwritten_overlay"
    EDGE_CASE_INVOICE = "edge_case_invoice"
    ADVERSARIAL = "adversarial"


class DatasetEntry(FrozenModel):
    """Single fixture record tracked inside ``manifest.json``."""

    doc_id: str = Field(min_length=1)
    file_path: str = Field(min_length=1)
    file_sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    annotation_path: str | None = None
    annotation_sha256: str | None = Field(
        default=None,
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
    )
    schema_name: str | None = None
    expected_route: str = Field(min_length=1)
    split: DatasetSplit
    category: FixtureCategory
    is_adversarial: bool = False
    expected_quarantine_reason: str | None = None
    math_valid: bool = True
    expected_keywords: tuple[str, ...] = ()
    pii_free: bool = True


class DatasetManifest(FrozenModel):
    """Versioned manifest describing a synthetic benchmark corpus."""

    manifest_version: str = Field(default="1.0.0", pattern=r"^\d+\.\d+\.\d+$")
    generator_seed: int
    entries: tuple[DatasetEntry, ...] = Field(min_length=1)


class DatasetVerificationReport(FrozenModel):
    """Summary returned when ``verify_dataset`` succeeds."""

    manifest_path: str
    total_entries: int
    adversarial_count: int
    split_counts: dict[str, int]
    category_counts: dict[str, int]


def compute_sha256(path: Path) -> str:
    """Compute streaming SHA-256 hex digest for a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(HASH_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(manifest_path: Path) -> DatasetManifest:
    """Parse and validate a dataset manifest JSON file."""
    if not manifest_path.is_file():
        raise DatasetIntegrityError(
            f"Manifest file not found: {manifest_path}",
            context={"manifest_path": str(manifest_path)},
        )
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        return DatasetManifest.model_validate(raw)
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        raise DatasetIntegrityError(
            f"Invalid dataset manifest at {manifest_path}: {exc}",
            context={"manifest_path": str(manifest_path)},
        ) from exc


def _validate_invoice_annotation(payload: object, entry: DatasetEntry) -> None:
    try:
        inv = InvoiceDocumentV1.model_validate(payload)
    except ValidationError as exc:
        raise DatasetIntegrityError(
            f"Schema-invalid invoice annotation for {entry.doc_id}: {exc}",
            context={"doc_id": entry.doc_id},
        ) from exc

    if not entry.math_valid:
        return

    line_sum = sum(
        (
            item.quantity * item.unit_price.amount
            - (item.discount.amount if item.discount else Decimal("0"))
            for item in inv.line_items
        ),
        Decimal("0"),
    )
    if line_sum != inv.subtotal.amount:
        raise DatasetIntegrityError(
            f"Invoice line-item sum ({line_sum}) != subtotal ({inv.subtotal.amount}) "
            f"for {entry.doc_id}.",
            context={"doc_id": entry.doc_id},
        )
    discount = inv.header_discount.amount if inv.header_discount else Decimal("0")
    shipping = inv.shipping.amount if inv.shipping else Decimal("0")
    computed_total = inv.subtotal.amount + inv.tax_total.amount - discount + shipping
    if computed_total != inv.grand_total.amount:
        raise DatasetIntegrityError(
            f"Invoice computed grand_total ({computed_total}) != "
            f"annotated grand_total ({inv.grand_total.amount}) for {entry.doc_id}.",
            context={"doc_id": entry.doc_id},
        )


def _validate_statement_annotation(payload: object, entry: DatasetEntry) -> None:
    try:
        stmt = FinancialStatementV1.model_validate(payload)
    except ValidationError as exc:
        raise DatasetIntegrityError(
            f"Schema-invalid financial statement annotation for {entry.doc_id}: {exc}",
            context={"doc_id": entry.doc_id},
        ) from exc

    if not entry.math_valid:
        return

    if (
        stmt.total_assets is not None
        and stmt.total_liabilities is not None
        and stmt.total_equity is not None
    ):
        rhs = stmt.total_liabilities.amount + stmt.total_equity.amount
        if stmt.total_assets.amount != rhs:
            raise DatasetIntegrityError(
                f"Balance sheet mismatch for {entry.doc_id}: "
                f"assets ({stmt.total_assets.amount}) != L+E ({rhs}).",
                context={"doc_id": entry.doc_id},
            )


def _validate_annotation_file(base_dir: Path, entry: DatasetEntry) -> None:
    if entry.annotation_path is None:
        if not entry.is_adversarial:
            raise DatasetIntegrityError(
                f"Non-adversarial entry {entry.doc_id} is missing annotation_path.",
                context={"doc_id": entry.doc_id},
            )
        return

    ann_path = base_dir / entry.annotation_path
    if not ann_path.is_file():
        raise DatasetIntegrityError(
            f"Annotation file missing for {entry.doc_id}: {ann_path}",
            context={"doc_id": entry.doc_id},
        )
    actual_sha = compute_sha256(ann_path)
    if entry.annotation_sha256 is not None and actual_sha != entry.annotation_sha256:
        raise DatasetIntegrityError(
            f"Annotation SHA-256 mismatch for {entry.doc_id}.",
            context={
                "doc_id": entry.doc_id,
                "expected": entry.annotation_sha256,
                "actual": actual_sha,
            },
        )

    try:
        payload: object = json.loads(ann_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DatasetIntegrityError(
            f"Failed reading annotation JSON for {entry.doc_id}: {exc}",
            context={"doc_id": entry.doc_id},
        ) from exc

    if entry.schema_name == "invoice_v1":
        _validate_invoice_annotation(payload, entry)
    elif entry.schema_name == "financial_statement_v1":
        _validate_statement_annotation(payload, entry)
    elif not entry.is_adversarial:
        raise DatasetIntegrityError(
            f"Unknown schema_name {entry.schema_name!r} for {entry.doc_id}.",
            context={"doc_id": entry.doc_id},
        )


def verify_dataset(manifest_path: Path) -> DatasetVerificationReport:
    """Verify every fixture checksum, PII flag, annotation schema, and math invariant."""
    manifest = load_manifest(manifest_path)
    base_dir = manifest_path.parent
    seen_ids: set[str] = set()
    split_counts: dict[str, int] = {s.value: 0 for s in DatasetSplit}
    category_counts: dict[str, int] = {}
    adversarial_count = 0

    for entry in manifest.entries:
        if entry.doc_id in seen_ids:
            raise DatasetIntegrityError(
                f"Duplicate doc_id in manifest: {entry.doc_id}",
                context={"doc_id": entry.doc_id},
            )
        seen_ids.add(entry.doc_id)

        if not entry.pii_free:
            raise DatasetIntegrityError(
                f"Fixture {entry.doc_id} is not marked pii_free=True.",
                context={"doc_id": entry.doc_id},
            )

        fixture_path = base_dir / entry.file_path
        if not fixture_path.is_file():
            raise DatasetIntegrityError(
                f"Fixture file missing for {entry.doc_id}: {fixture_path}",
                context={"doc_id": entry.doc_id},
            )
        actual_file_sha = compute_sha256(fixture_path)
        if actual_file_sha != entry.file_sha256:
            raise DatasetIntegrityError(
                f"Fixture SHA-256 mismatch for {entry.doc_id}.",
                context={
                    "doc_id": entry.doc_id,
                    "expected": entry.file_sha256,
                    "actual": actual_file_sha,
                },
            )

        _validate_annotation_file(base_dir, entry)

        split_counts[entry.split.value] += 1
        cat = entry.category.value
        category_counts[cat] = category_counts.get(cat, 0) + 1
        if entry.is_adversarial:
            adversarial_count += 1

    return DatasetVerificationReport(
        manifest_path=str(manifest_path),
        total_entries=len(manifest.entries),
        adversarial_count=adversarial_count,
        split_counts=split_counts,
        category_counts=category_counts,
    )


def load_entries(
    manifest_path: Path,
    *,
    split: DatasetSplit | None = None,
    include_adversarial: bool = False,
) -> list[DatasetEntry]:
    """Load verified dataset entries filtered by optional split and adversarial flag."""
    manifest = load_manifest(manifest_path)
    results: list[DatasetEntry] = []
    for entry in manifest.entries:
        if split is not None and entry.split != split:
            continue
        if not include_adversarial and entry.is_adversarial:
            continue
        results.append(entry)
    return results
