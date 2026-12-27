# Enterprise AI Document Extraction Pipeline (`docpipe`)

A production-grade, fault-tolerant, auditable **AI Document Extraction Pipeline** built on **Hexagonal Architecture (Ports & Adapters)**, **Contract-First Pydantic v2 schemas**, and **Deterministic `Decimal` Verification** — designed to run at **`$0` incremental cost** using permissive open-source tooling and Google AI Pro entitlements, while remaining drop-in swappable for paid enterprise APIs.

## Highlights
- **Zero-Cost First, Upgrade-Ready:** Every external system (parser, LLM, storage, DB, telemetry) sits behind a `typing.Protocol` port in `src/docpipe/ports/`. See [docs/runbooks/upgrade_to_paid.md](docs/runbooks/upgrade_to_paid.md) for drop-in paid replacements.
- **Dual Parallel Schemas:** `InvoiceDocumentV1` (Invoices/POs/Credit Notes) and `FinancialStatementV1` (multi-page statements with explicit `ScaleUnit`: `UNITS` / `THOUSANDS` / `MILLIONS` / `BILLIONS`).
- **Zero Silent Errors:** Strict `Decimal`-only math (`AST`-verified zero `float` in `domain/rules/`), exact numeric evidence grounding (fuzzy digit matching forbidden), SHA-256 provenance chaining, and trigger-enforced append-only `audit_events`.
- **Defense in Depth:** Magic-byte quarantine, zip-bomb & symlink checks, randomized XML prompt-injection delimiters, pre-flight `BudgetGuard` kill-switch, RPM/TPM/RPD rate limiting, circuit breaker, and PII/secret log redaction.
- **Verified Benchmarks & Testing:** 84 automated tests (`unit`, `property`, `contract`, `integration`, `security`) passing in ~8s with `92%` coverage, `mypy --strict`, `ruff`, and `import-linter` architecture checks. `PyPdfiumFastParser` baseline: **185.2 pages/sec** on CPU ([docs/benchmarks/parser_baseline.md](docs/benchmarks/parser_baseline.md)).

## Quick Start
```bash
# Install dev environment from locked uv.lock
make setup

# Run lint, format, strict mypy, architecture contracts, and full test suite
make check-all

# Verify synthetic benchmark corpus (60 labeled PDFs + 10 adversarial fixtures)
uv run docpipe dataset verify --manifest datasets/manifest.json

# Export versioned JSON Schemas
uv run docpipe schemas export --output-dir docs/schemas
```

## Optional Runtime Stacks
```bash
# Install Docling (MIT) for complex tables/OCR/Office docs
uv sync --extra parsing

# Install Google GenAI SDK for live Gemini Free Tier / AI Pro credits
uv sync --extra llm

# Launch FastAPI HITL API + Streamlit workbench locally
docker compose up --build
```

## Documentation
- **Software Requirements Document:** [docs/SRD.md](docs/SRD.md)
- **Architecture Decision Records:** [docs/adr/](docs/adr/)
- **OWASP LLM Top 10 Checklist:** [docs/security/owasp_llm_checklist.md](docs/security/owasp_llm_checklist.md)
- **Upgrade to Paid APIs Guide:** [docs/runbooks/upgrade_to_paid.md](docs/runbooks/upgrade_to_paid.md)
- **Day-2 Operations & DR Runbook:** [docs/runbooks/operations.md](docs/runbooks/operations.md)
- **Changelog:** [CHANGELOG.md](CHANGELOG.md)
