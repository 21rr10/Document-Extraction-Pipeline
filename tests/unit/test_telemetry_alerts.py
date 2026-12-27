"""Unit tests for PII redaction, TelemetryPort resilience, structlog config, and alerts."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import pytest
import structlog

from docpipe.adapters.telemetry.pii_redactor import (
    redact_mapping,
    redact_text,
    structlog_pii_processor,
)
from docpipe.adapters.telemetry.structlog_cfg import configure_logging
from docpipe.adapters.telemetry.tracer import InMemoryTelemetry, ResilientTelemetry
from docpipe.services.alerts import AlertEvaluator, OperationalSnapshot


def test_pii_redactor_scrubs_secrets_and_pii() -> None:
    canary_key = "AIzaSyD" + "A1b2C3d4E5f6G7h8I9j0K1"
    raw = f"key={canary_key} email=alice@example.com ssn=123-45-6789 card=4111-1111-1111-1111"
    cleaned = redact_text(raw)
    assert canary_key not in cleaned
    assert "alice@example.com" not in cleaned
    assert "123-45-6789" not in cleaned
    assert "4111-1111-1111-1111" not in cleaned
    assert "[REDACTED_API_KEY]" in cleaned
    assert "[REDACTED_EMAIL]" in cleaned
    assert "[REDACTED_SSN]" in cleaned
    assert "[REDACTED_CARD]" in cleaned

    nested = redact_mapping(
        {
            "gemini_api_key": "secret-value",
            "meta": {"contact": "bob@company.org"},
            "items": ["safe", "sk-" + "x" * 24],
            "count": 3,
        }
    )
    assert nested["gemini_api_key"] == "[REDACTED_SECRET]"
    assert nested["meta"]["contact"] == "[REDACTED_EMAIL]"
    assert nested["items"][1] == "[REDACTED_API_KEY]"
    assert nested["count"] == 3

    event = structlog_pii_processor(None, "info", {"event": "call", "api_key": "abc"})
    assert event["api_key"] == "[REDACTED_SECRET]"

    configure_logging(redact_pii=True)
    log = structlog.get_logger("docpipe.test")
    assert log is not None


def test_in_memory_telemetry_and_resilient_fallback() -> None:
    tel = InMemoryTelemetry(redact=True)
    with tel.start_span("extract", {"email": "user@test.com"}):
        tel.record_metric("latency_ms", 42.0, {"tier": "TIER_1"})
        tel.record_error(ValueError("boom"), {"api_key": "secret"})

    assert len(tel.spans) == 1
    assert tel.spans[0].attributes["email"] == "[REDACTED_EMAIL]"
    assert tel.spans[0].error_type is None
    assert len(tel.metrics) == 1
    assert tel.errors[0][1]["api_key"] == "[REDACTED_SECRET]"

    with pytest.raises(RuntimeError), tel.start_span("failing_stage"):
        raise RuntimeError("stage failed")
    assert tel.spans[-1].error_type == "RuntimeError"

    class _BrokenCollector:
        @contextmanager
        def start_span(self, name: str, attributes: dict[str, str] | None = None) -> Iterator[None]:
            raise ConnectionError("collector down")
            yield  # pragma: no cover

        def record_metric(
            self, name: str, value: float, tags: dict[str, str] | None = None
        ) -> None:
            raise ConnectionError("collector down")

        def record_error(self, error: Exception, context: dict[str, str] | None = None) -> None:
            raise ConnectionError("collector down")

    resilient = ResilientTelemetry(_BrokenCollector())
    with resilient.start_span("parse"):
        resilient.record_metric("pages", 1.0)
        resilient.record_error(RuntimeError("x"))
    assert resilient.dropped_events == 3


def test_alert_evaluator() -> None:
    evaluator = AlertEvaluator()
    assert evaluator.evaluate(OperationalSnapshot()) == ()

    alerts = evaluator.evaluate(
        OperationalSnapshot(
            hitl_rate=0.40,
            provider_error_rate=0.10,
            budget_utilization=0.85,
            current_p95_latency_ms=500.0,
            baseline_p95_latency_ms=150.0,
        )
    )
    codes = {a.code for a in alerts}
    assert codes == {
        "HITL_RATE_HIGH",
        "PROVIDER_ERROR_RATE_HIGH",
        "BUDGET_CAP_APPROACHING",
        "P95_LATENCY_REGRESSION",
    }
