"""Paired bootstrap confidence intervals, regression gates, and Markdown report rendering."""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass

from docpipe.eval.metrics import EvalSummary


@dataclass(frozen=True)
class BootstrapCI:
    """Confidence interval for paired mean difference (candidate - baseline)."""

    mean_diff: float
    ci_low: float
    ci_high: float
    resamples: int


def paired_bootstrap_ci(
    baseline_scores: Sequence[float],
    candidate_scores: Sequence[float],
    *,
    resamples: int = 1000,
    alpha: float = 0.05,
    seed: int = 42,
) -> BootstrapCI:
    """Compute deterministic paired bootstrap CI for ``candidate - baseline``."""
    if len(baseline_scores) != len(candidate_scores):
        raise ValueError("baseline_scores and candidate_scores must have equal length.")
    n = len(baseline_scores)
    if n == 0:
        return BootstrapCI(mean_diff=0.0, ci_low=0.0, ci_high=0.0, resamples=resamples)

    diffs = [c - b for b, c in zip(baseline_scores, candidate_scores, strict=True)]
    observed = sum(diffs) / n
    rng = random.Random(seed)  # noqa: S311 — deterministic statistical bootstrap
    means: list[float] = []
    for _ in range(resamples):
        sample_sum = sum(diffs[rng.randrange(n)] for _ in range(n))
        means.append(sample_sum / n)
    means.sort()
    low_idx = max(0, int((alpha / 2.0) * resamples))
    high_idx = min(resamples - 1, int((1.0 - alpha / 2.0) * resamples))
    return BootstrapCI(
        mean_diff=round(observed, 4),
        ci_low=round(means[low_idx], 4),
        ci_high=round(means[high_idx], 4),
        resamples=resamples,
    )


@dataclass(frozen=True)
class RegressionThresholds:
    """CI promotion gate limits comparing candidate vs baseline summaries."""

    max_numeric_accuracy_drop: float = 0.005
    max_hitl_rate_increase: float = 0.03
    allow_auto_approve_precision_drop: bool = False


@dataclass(frozen=True)
class RegressionGateResult:
    """Result of evaluating a candidate run against regression thresholds."""

    passed: bool
    violations: tuple[str, ...]


def evaluate_regression_gate(
    baseline: EvalSummary,
    candidate: EvalSummary,
    thresholds: RegressionThresholds | None = None,
) -> RegressionGateResult:
    """Block promotion when accuracy, safety precision, or HITL rate regresses."""
    cfg = thresholds or RegressionThresholds()
    violations: list[str] = []

    if (
        not cfg.allow_auto_approve_precision_drop
        and candidate.auto_approve_precision < baseline.auto_approve_precision
    ):
        violations.append(
            f"auto_approve_precision dropped: "
            f"{baseline.auto_approve_precision:.4f} -> {candidate.auto_approve_precision:.4f}"
        )

    numeric_drop = baseline.numeric_accuracy - candidate.numeric_accuracy
    if numeric_drop > cfg.max_numeric_accuracy_drop:
        violations.append(
            f"numeric_accuracy dropped by {numeric_drop:.4f} "
            f"(max allowed {cfg.max_numeric_accuracy_drop:.4f})"
        )

    hitl_spike = candidate.hitl_escalation_rate - baseline.hitl_escalation_rate
    if hitl_spike > cfg.max_hitl_rate_increase:
        violations.append(
            f"hitl_escalation_rate spiked by {hitl_spike:.4f} "
            f"(max allowed {cfg.max_hitl_rate_increase:.4f})"
        )

    return RegressionGateResult(passed=not violations, violations=tuple(violations))


def render_markdown_report(summaries: Sequence[EvalSummary]) -> str:
    """Render a side-by-side Markdown benchmark comparison table."""
    lines = [
        "# Model & Parser Evaluation Matrix",
        "",
        "| Run | Docs | Field EM | Numeric Acc | Table F1 | Auto-Approve Prec | "
        "HITL Rate | Halluc. Rate | p95 (ms) | $/1k pages |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for s in summaries:
        lines.append(
            f"| `{s.run_name}` | {s.document_count} | {s.field_exact_match:.4f} | "
            f"{s.numeric_accuracy:.4f} | {s.table_f1:.4f} | {s.auto_approve_precision:.4f} | "
            f"{s.hitl_escalation_rate:.4f} | {s.hallucination_rate:.4f} | "
            f"{s.p95_latency_ms:.1f} | ${s.projected_cost_per_1k_pages_usd:.2f} |"
        )
    return "\n".join(lines) + "\n"
