# ADR-0001: Hexagonal Architecture (Ports & Adapters)

- **Status:** Accepted
- **Date:** 2026-12-27

## Context
The pipeline integrates with document parsers, LLM APIs, storage backends, databases, and observability collectors. We want to build at `$0` extra cost today while allowing drop-in replacement with paid enterprise APIs (e.g., Reducto, Google Document AI, Vertex AI, PostgreSQL) without rewriting business logic.

## Decision
Use **Hexagonal Architecture (Ports & Adapters)**:
- `docpipe.domain` contains pure Pydantic v2 contracts, `Decimal` math, state transitions, and error types with **zero external I/O**.
- `docpipe.ports` defines `typing.Protocol` interfaces for every external boundary.
- `docpipe.adapters` contains interchangeable implementations.
- Enforcement is automated in CI via `import-linter` (`make arch-check`).

## Consequences
- Core logic is unit- and property-testable in milliseconds without network or database setup.
- Swapping any external vendor requires writing one adapter and changing configuration.
