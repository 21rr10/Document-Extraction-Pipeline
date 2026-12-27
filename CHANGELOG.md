# Changelog

All notable changes to this project are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Conventional Commits.

## [1.0.0] - 2026-12-27

### Added
- **Governance & Architecture:** Hexagonal package layout, `uv.lock`, `ruff`, `mypy --strict`, `import-linter`, GitHub Actions CI, `.pre-commit-config.yaml`, and ADRs 0001–0003.
- **Core Domain & Contracts:** `DocPipeError` hierarchy, strict `Decimal`-only `Money` value object, `DocumentState` transition table, `InvoiceDocumentV1`, `FinancialStatementV1` (with `ScaleUnit`), `GenericFormV1`, exported JSON Schemas, and 6 typed `Protocol` ports.
- **Synthetic Benchmark Corpus:** Deterministic generator (`scripts/generate_synthetic_corpus.py`) producing 60 labeled business PDFs + 10 adversarial/corrupt fixtures with SHA-256 `manifest.json` and stratified `dev`/`val`/`holdout` splits.
- **Ingestion & Quarantine:** Atomic sharded `LocalFsArtifactStore`, pure-Python magic-byte validation, streaming SHA-256 hashing, zip-bomb/encryption/JS/page-limit guards, and symlink/traversal rejection.
- **Pre-Flight & Triage:** Apache-2.0 `pypdfium2` page profiler, Pillow projection-profile deskew preprocessing, mixed digital+scan per-page routing, and YAML-configurable `TriageRouter`.
- **Hybrid Parsing Adapters:** `PyPdfiumFastParser` (185.2 pages/s CPU baseline), lazy-loaded `DoclingParser` with worker recycle guard, and Colab GPU batch worker notebook.
- **Hardened LLM Client:** `GeminiStructuredExtractor` with `RateLimiter` (RPM/TPM/RPD), `BudgetGuard` pre-flight spend cap, 3-state `CircuitBreaker`, SQLite WAL `SqliteResponseCache` (`REPLAY_ONLY` CI mode), and versioned `PromptRegistry`.
- **Extraction Engine:** Overlapping page-window chunking, randomized XML prompt-injection delimiters, deterministic overlap deduplication, and recursive `MAX_TOKENS` chunk splitting.
- **Deterministic Validation & Retry:** Pure `Decimal` invoice and balance-sheet rule sets driven by `config/validation_policy.yaml` (AST-verified zero `float`), Hypothesis fuzz tests, and `SelfHealingRetryRunner` with tier escalation and oscillation early-exit.
- **Evidence Grounding & Provenance:** Locale-aware exact numeric grounding (fuzzy digits forbidden), bbox evidence spans, `ConfidenceScorer` auto-approve gate, and SHA-256 provenance chaining.
- **Persistence & Analytics:** SQLite WAL repository, versioned migrations, trigger-enforced append-only `audit_events`, Online Backup API, and DuckDB Parquet / JSON export.
- **Orchestration & CLI:** Durable `PipelineRunner` with idempotency keys, poison-pill batch isolation (`exit_code=2`), and `docpipe` CLI (`schemas`, `dataset`, `status`, `stats`, `export`, `db`).
- **HITL Layer:** Priority `ReviewService` with TTL claim locks, live re-validation, audited override diffs, golden-export flag, decoupled FastAPI service, bbox overlay renderer, and thin Streamlit UI.
- **Evaluation Harness:** Field EM/NEM, `Decimal` accuracy, order-independent `line_item_f1`, paired bootstrap CI, CI regression gate, Markdown reporter, and pinned `eval/promptfooconfig.yaml`.
- **Observability & Release:** Bounded linear-time PII/secret redactor, `structlog` JSON config, fault-tolerant `ResilientTelemetry`, `AlertEvaluator`, non-root `Dockerfile`, `docker-compose.yml`, OWASP LLM Top 10 checklist, and operations/upgrade runbooks.
