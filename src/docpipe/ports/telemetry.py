"""Observability and telemetry port."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Protocol


class TelemetryPort(Protocol):
    """Port for OpenTelemetry tracing, metrics, and error reporting."""

    @contextmanager
    def start_span(self, name: str, attributes: dict[str, str] | None = None) -> Iterator[None]:
        """Context manager wrapping a traced pipeline stage."""

    def record_metric(
        self,
        name: str,
        value: float,
        tags: dict[str, str] | None = None,
    ) -> None:
        """Record a numeric metric sample."""

    def record_error(self, error: Exception, context: dict[str, str] | None = None) -> None:
        """Record a structured error event."""
