# Enterprise AI Document Extraction Pipeline (`docpipe`)

A production-grade, fault-tolerant, auditable **AI Document Extraction Pipeline** built on **Hexagonal Architecture (Ports & Adapters)**, **Contract-First Pydantic v2 schemas**, and **Deterministic `Decimal` Verification** — designed to run at **`$0` incremental cost** using permissive open-source tooling and Google AI Pro entitlements, while remaining drop-in swappable for paid enterprise APIs.

## Status
- **Phase 0:** Initial project structure, tooling config, CI, and approved SRD (`docs/SRD.md`).
- **Next:** Phase 1 — Core domain models (`InvoiceDocumentV1`, `FinancialStatementV1`), `Money` (`Decimal`), state machine, and typed port protocols.

## Quick Start
```bash
make setup
make check-all
```

## Documentation
- **Software Requirements Document (16-phase roadmap):** [docs/SRD.md](docs/SRD.md)
- **Architecture Decision Records:** `docs/adr/`
