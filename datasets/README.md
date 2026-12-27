# Synthetic Benchmark Corpus (`datasets/`)

All fixtures in this directory are **100% synthetic and PII-free**, generated deterministically via `scripts/generate_synthetic_corpus.py`.

## Contents
- `manifest.json` — Versioned index containing SHA-256 checksums, stratified splits (`dev` 50% / `val` 25% / `holdout` 25%), expected triage routes, and category metadata.
- `annotations_schema.json` — JSON Schema for `DatasetManifest`.
- `fixtures/` — 60 synthetic business PDFs + 10 adversarial/corrupt fixtures:
  - `digital_invoice/` (20)
  - `multipage_invoice/` (10)
  - `financial_statement/` (12, covering `UNITS`, `THOUSANDS`, `MILLIONS`, `BILLIONS`)
  - `scanned_degraded/` (6, rotated + speckled grayscale scan PDFs)
  - `handwritten_overlay/` (6, tilted handwritten approval overlays)
  - `edge_case_invoice/` (6, credit notes, negative line items, zero-total, missing PO)
  - `adversarial/` (10, zero-byte, disguised `.exe`, truncated PDF, `/Encrypt`, 205-page overflow, white-on-white prompt injection, invalid `.png`/`.docx`, corrupt xref, `/JavaScript`)
- `annotations/` — Schema-validated ground-truth JSON labels (`invoice_v1`, `financial_statement_v1`).

## Commands
```bash
# Regenerate deterministically (default seed=42)
uv run python scripts/generate_synthetic_corpus.py --output-dir datasets --seed 42

# Verify all SHA-256 checksums, PII flags, schemas, and math invariants
uv run docpipe dataset verify --manifest datasets/manifest.json
```
