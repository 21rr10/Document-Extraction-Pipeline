# ADR-0002: Zero-Cost Primary Tech Stack with Permissive Licenses

- **Status:** Accepted
- **Date:** 2026-12-27

## Context
This project is built as an enterprise-grade portfolio/interview showcase at `$0` incremental spend using open-source Python tools and Google AI Pro entitlements, with clean licensing for public GitHub distribution.

## Decision
- **PDF Parsing:** `pypdfium2` + `pdfplumber` (Apache-2.0 / MIT) for born-digital fast path; `Docling` (MIT) for complex layouts/tables/OCR. `PyMuPDF4LLM` (AGPLv3) is excluded from default installs.
- **LLM Extraction:** `google-genai` SDK defaulting to Mode A (`$0` Free Tier: `gemini-helium`, `gemini-4-hydrogen`); Mode B (`$10/mo` AI Pro credits: `gemini-4-neon`) is toggleable via config.
- **Storage & Analytics:** SQLite (WAL mode) + DuckDB/Parquet.
- **HITL & Eval:** FastAPI + Streamlit, `pytest` native metrics + Promptfoo (pinned) + MLflow.

## Consequences
- Zero recurring cost and no AGPL license obligations.
- Synthetic/non-sensitive corpus ensures safe use of Free Tier APIs.
