"""Threshold-based operational alerting evaluator."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AlertThresholds:
    """Configurable thresholds for post-batch or scheduled alert checks."""

    max_hitl_rate: float = 0.25
    max_provider_error_rate: float = 0.05
    max_budget_utilization: float = 0.80
    max_p95_latency_ratio: float = 2.0


@dataclass(frozen=True)
class OperationalSnapshot:
    """Observed operational metrics evaluated against ``AlertThresholds``."""

    hitl_rate: float = 0.0
    provider_error_rate: float = 0.0
    budget_utilization: float = 0.0
    current_p95_latency_ms: float = 0.0
    baseline_p95_latency_ms: float = 0.0


@dataclass(frozen=True)
class AlertEvent:
    """Structured alert emitted when an operational threshold is breached."""

    code: str
    severity: str
    message: str
    observed: float
    threshold: float


class AlertEvaluator:
    """Evaluates operational KPI snapshots against threshold rules."""

    def __init__(self, thresholds: AlertThresholds | None = None) -> None:
        self._thresholds = thresholds or AlertThresholds()

    def evaluate(self, snapshot: OperationalSnapshot) -> tuple[AlertEvent, ...]:
        """Return all triggered alerts for the given operational snapshot."""
        t = self._thresholds
        alerts: list[AlertEvent] = []

        if snapshot.hitl_rate > t.max_hitl_rate:
            alerts.append(
                AlertEvent(
                    code="HITL_RATE_HIGH",
                    severity="WARNING",
                    message="HITL escalation rate exceeded threshold.",
                    observed=snapshot.hitl_rate,
                    threshold=t.max_hitl_rate,
                )
            )
        if snapshot.provider_error_rate > t.max_provider_error_rate:
            alerts.append(
                AlertEvent(
                    code="PROVIDER_ERROR_RATE_HIGH",
                    severity="CRITICAL",
                    message="LLM provider error rate exceeded threshold.",
                    observed=snapshot.provider_error_rate,
                    threshold=t.max_provider_error_rate,
                )
            )
        if snapshot.budget_utilization >= t.max_budget_utilization:
            alerts.append(
                AlertEvent(
                    code="BUDGET_CAP_APPROACHING",
                    severity="CRITICAL",
                    message="Monthly API credit utilization reached alert threshold.",
                    observed=snapshot.budget_utilization,
                    threshold=t.max_budget_utilization,
                )
            )
        if (
            snapshot.baseline_p95_latency_ms > 0.0
            and (snapshot.current_p95_latency_ms / snapshot.baseline_p95_latency_ms)
            > t.max_p95_latency_ratio
        ):
            ratio = round(snapshot.current_p95_latency_ms / snapshot.baseline_p95_latency_ms, 2)
            alerts.append(
                AlertEvent(
                    code="P95_LATENCY_REGRESSION",
                    severity="WARNING",
                    message="p95 latency regressed above baseline ratio.",
                    observed=ratio,
                    threshold=t.max_p95_latency_ratio,
                )
            )

        return tuple(alerts)
