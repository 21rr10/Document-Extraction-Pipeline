"""Field-level, table-level, and operational pipeline evaluation metrics."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

_WS_RE = re.compile(r"\s+")


def exact_match(predicted: str | None, expected: str | None) -> float:
    """Return 1.0 if strings match verbatim, else 0.0."""
    if predicted is None and expected is None:
        return 1.0
    if predicted is None or expected is None:
        return 0.0
    return 1.0 if predicted == expected else 0.0


def normalized_exact_match(predicted: str | None, expected: str | None) -> float:
    """Return 1.0 if whitespace- and case-normalized strings match, else 0.0."""
    if predicted is None and expected is None:
        return 1.0
    if predicted is None or expected is None:
        return 0.0
    norm_p = _WS_RE.sub(" ", predicted.strip()).lower()
    norm_e = _WS_RE.sub(" ", expected.strip()).lower()
    return 1.0 if norm_p == norm_e else 0.0


def numeric_exact_match(
    predicted: Decimal | str | None,
    expected: Decimal | str | None,
) -> float:
    """Return 1.0 if canonical Decimal representations are exactly equal."""
    if predicted is None and expected is None:
        return 1.0
    if predicted is None or expected is None:
        return 0.0
    try:
        dec_p = predicted if isinstance(predicted, Decimal) else Decimal(str(predicted).strip())
        dec_e = expected if isinstance(expected, Decimal) else Decimal(str(expected).strip())
    except InvalidOperation:
        return 0.0
    return 1.0 if dec_p == dec_e else 0.0


def line_item_f1(
    predicted_keys: Sequence[tuple[str, ...]],
    expected_keys: Sequence[tuple[str, ...]],
) -> float:
    """Compute order-independent F1 over canonicalized line-item key tuples."""
    if not predicted_keys and not expected_keys:
        return 1.0
    if not predicted_keys or not expected_keys:
        return 0.0
    pred_set = {tuple(k.strip().lower() for k in row) for row in predicted_keys}
    exp_set = {tuple(k.strip().lower() for k in row) for row in expected_keys}
    tp = len(pred_set & exp_set)
    if tp == 0:
        return 0.0
    precision = tp / len(pred_set)
    recall = tp / len(exp_set)
    return round((2 * precision * recall) / (precision + recall), 4)


def percentile(values: Sequence[float], pct: float) -> float:
    """Compute nearest-rank percentile on a non-empty numeric sequence."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil((pct / 100.0) * len(ordered)))
    return ordered[min(rank - 1, len(ordered) - 1)]


@dataclass(frozen=True)
class DocumentEvalRecord:
    """Per-document evaluation outcome used to aggregate run-level KPIs."""

    doc_id: str
    field_exact_match: float
    numeric_accuracy: float
    table_f1: float
    passed_validation: bool
    was_auto_approved: bool
    auto_approve_correct: bool
    was_hitl: bool
    has_hallucination: bool
    latency_ms: float
    cost_usd: float = 0.0
    page_count: int = 1


@dataclass(frozen=True)
class EvalSummary:
    """Aggregate benchmark metrics across a dataset split."""

    run_name: str
    document_count: int
    field_exact_match: float
    numeric_accuracy: float
    table_f1: float
    document_pass_rate: float
    hitl_escalation_rate: float
    auto_approve_precision: float
    hallucination_rate: float
    p50_latency_ms: float
    p95_latency_ms: float
    p99_latency_ms: float
    projected_cost_per_1k_pages_usd: float


def summarize_eval(run_name: str, records: Sequence[DocumentEvalRecord]) -> EvalSummary:
    """Aggregate per-document eval outcomes into an ``EvalSummary``."""
    n = len(records)
    if n == 0:
        return EvalSummary(
            run_name=run_name,
            document_count=0,
            field_exact_match=0.0,
            numeric_accuracy=0.0,
            table_f1=0.0,
            document_pass_rate=0.0,
            hitl_escalation_rate=0.0,
            auto_approve_precision=1.0,
            hallucination_rate=0.0,
            p50_latency_ms=0.0,
            p95_latency_ms=0.0,
            p99_latency_ms=0.0,
            projected_cost_per_1k_pages_usd=0.0,
        )

    latencies = [r.latency_ms for r in records]
    auto_approved = [r for r in records if r.was_auto_approved]
    auto_precision = (
        sum(1 for r in auto_approved if r.auto_approve_correct) / len(auto_approved)
        if auto_approved
        else 1.0
    )
    total_pages = max(1, sum(r.page_count for r in records))
    total_cost = sum(r.cost_usd for r in records)

    return EvalSummary(
        run_name=run_name,
        document_count=n,
        field_exact_match=round(sum(r.field_exact_match for r in records) / n, 4),
        numeric_accuracy=round(sum(r.numeric_accuracy for r in records) / n, 4),
        table_f1=round(sum(r.table_f1 for r in records) / n, 4),
        document_pass_rate=round(sum(1 for r in records if r.passed_validation) / n, 4),
        hitl_escalation_rate=round(sum(1 for r in records if r.was_hitl) / n, 4),
        auto_approve_precision=round(auto_precision, 4),
        hallucination_rate=round(sum(1 for r in records if r.has_hallucination) / n, 4),
        p50_latency_ms=round(percentile(latencies, 50.0), 2),
        p95_latency_ms=round(percentile(latencies, 95.0), 2),
        p99_latency_ms=round(percentile(latencies, 99.0), 2),
        projected_cost_per_1k_pages_usd=round((total_cost / total_pages) * 1000.0, 4),
    )
