"""Unit tests for eval metrics, bootstrap CI, regression gate, and Markdown reporter."""

from __future__ import annotations

from decimal import Decimal

import pytest

from docpipe.eval.comparator import (
    evaluate_regression_gate,
    paired_bootstrap_ci,
    render_markdown_report,
)
from docpipe.eval.metrics import (
    DocumentEvalRecord,
    exact_match,
    line_item_f1,
    normalized_exact_match,
    numeric_exact_match,
    percentile,
    summarize_eval,
)


def test_field_and_table_metrics() -> None:
    assert exact_match("Acme", "Acme") == 1.0
    assert exact_match("Acme", "acme") == 0.0
    assert exact_match(None, None) == 1.0
    assert exact_match("Acme", None) == 0.0

    assert normalized_exact_match("  Acme   Corp ", "acme corp") == 1.0
    assert normalized_exact_match(None, None) == 1.0
    assert normalized_exact_match("a", None) == 0.0

    assert numeric_exact_match(Decimal("100.00"), "100.0") == 1.0
    assert numeric_exact_match("100.00", "100.01") == 0.0
    assert numeric_exact_match("not-a-num", "100.00") == 0.0
    assert numeric_exact_match(None, None) == 1.0
    assert numeric_exact_match("1", None) == 0.0

    # Order-independent row matching
    pred = [("Beta", "20"), ("Alpha", "10"), ("Extra", "5")]
    exp = [("Alpha", "10"), ("Beta", "20")]
    # precision = 2/3, recall = 1.0 -> F1 = 0.8
    assert line_item_f1(pred, exp) == 0.8
    assert line_item_f1([], []) == 1.0
    assert line_item_f1([("A", "1")], []) == 0.0
    assert line_item_f1([("X", "9")], exp) == 0.0

    assert percentile([], 95) == 0.0
    assert percentile([10.0, 20.0, 30.0, 40.0], 50) == 20.0
    assert percentile([10.0, 20.0, 30.0, 40.0], 95) == 40.0


def test_summarize_eval_bootstrap_ci_and_regression_gate() -> None:
    assert summarize_eval("empty", []).document_count == 0

    baseline_recs = [
        DocumentEvalRecord(
            doc_id="d1",
            field_exact_match=1.0,
            numeric_accuracy=1.0,
            table_f1=1.0,
            passed_validation=True,
            was_auto_approved=True,
            auto_approve_correct=True,
            was_hitl=False,
            has_hallucination=False,
            latency_ms=100.0,
            cost_usd=0.0,
            page_count=2,
        ),
        DocumentEvalRecord(
            doc_id="d2",
            field_exact_match=0.9,
            numeric_accuracy=1.0,
            table_f1=0.9,
            passed_validation=True,
            was_auto_approved=False,
            auto_approve_correct=False,
            was_hitl=True,
            has_hallucination=False,
            latency_ms=200.0,
            cost_usd=0.0,
            page_count=2,
        ),
    ]
    degraded_recs = [
        DocumentEvalRecord(
            doc_id="d1",
            field_exact_match=0.8,
            numeric_accuracy=0.8,
            table_f1=0.7,
            passed_validation=False,
            was_auto_approved=True,
            auto_approve_correct=False,  # Safety regression!
            was_hitl=False,
            has_hallucination=True,
            latency_ms=150.0,
            cost_usd=0.02,
            page_count=2,
        ),
        DocumentEvalRecord(
            doc_id="d2",
            field_exact_match=0.8,
            numeric_accuracy=0.9,
            table_f1=0.8,
            passed_validation=False,
            was_auto_approved=False,
            auto_approve_correct=False,
            was_hitl=True,
            has_hallucination=False,
            latency_ms=250.0,
            cost_usd=0.02,
            page_count=2,
        ),
    ]

    base = summarize_eval("gemini-helium-v1", baseline_recs)
    bad = summarize_eval("gemini-helium-bad-prompt", degraded_recs)
    assert base.auto_approve_precision == 1.0
    assert base.hitl_escalation_rate == 0.5
    assert bad.auto_approve_precision == 0.0
    assert bad.projected_cost_per_1k_pages_usd == 10.0

    # Promotion gate passes when comparing identical baseline
    assert evaluate_regression_gate(base, base).passed is True

    # Promotion gate MUST block degraded candidate
    gate = evaluate_regression_gate(base, bad)
    assert gate.passed is False
    assert any("auto_approve_precision" in v for v in gate.violations)
    assert any("numeric_accuracy" in v for v in gate.violations)

    # Paired bootstrap CI is deterministic for fixed seed
    ci1 = paired_bootstrap_ci([0.8, 0.9, 0.85, 0.9], [0.95, 0.95, 0.95, 0.95], seed=7)
    ci2 = paired_bootstrap_ci([0.8, 0.9, 0.85, 0.9], [0.95, 0.95, 0.95, 0.95], seed=7)
    assert ci1 == ci2
    assert ci1.mean_diff > 0.0
    assert ci1.ci_low <= ci1.mean_diff <= ci1.ci_high

    assert paired_bootstrap_ci([], []).mean_diff == 0.0
    with pytest.raises(ValueError, match="equal length"):
        paired_bootstrap_ci([1.0], [1.0, 2.0])

    md = render_markdown_report([base, bad])
    assert "| `gemini-helium-v1` |" in md
    assert "| `gemini-helium-bad-prompt` |" in md
