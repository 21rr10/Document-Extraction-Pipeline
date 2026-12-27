# ADR-0003: Strict Decimal Arithmetic for Monetary Values

- **Status:** Accepted
- **Date:** 2026-12-27

## Context
Binary floating-point (`float`) introduces silent rounding artifacts (e.g., `0.1 + 0.2 != 0.3`) that are unacceptable in invoice reconciliation and financial statement validation.

## Decision
- All monetary quantities, unit prices, tax rates, discounts, and totals MUST use `decimal.Decimal` wrapped in a `Money` value object with an explicit ISO-4217 currency code.
- Financial statements carry an explicit `ScaleUnit` (`UNITS`, `THOUSANDS`, `MILLIONS`, `BILLIONS`).
- Validation tolerances are driven by a configurable `ValidationPolicy` YAML strategy (default `0.00` pass, `±0.01` `WARNING`, `> 0.01` `BLOCKER` for invoices; `±1` display unit `WARNING` for statements).

## Consequences
- Eliminates floating-point drift across extraction, validation, serialization, and analytics.
- Cross-currency arithmetic fails loudly with `CurrencyMismatchError`.
