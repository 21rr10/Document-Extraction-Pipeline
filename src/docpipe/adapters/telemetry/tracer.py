"""OpenTelemetry-style tracer and resilient no-op fallback implementing TelemetryPort."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from docpipe.adapters.telemetry.pii_redactor import redact_mapping
from docpipe.ports.telemetry import TelemetryPort


@dataclass(frozen=True)
class RecordedSpan:
    """Immutable span record captured in memory or forwarded to OTLP/Langfuse/Phoenix."""

    name: str
    attributes: dict[str, str]
    duration_ms: float
    error_type: str | None = None


class InMemoryTelemetry:
    """Thread-safe ``TelemetryPort`` implementation suitable for tests and local inspection."""

    def __init__(self, *, redact: bool = True) -> None:
        self._redact = redact
        self._lock = threading.Lock()
        self.spans: list[RecordedSpan] = []
        self.metrics: list[tuple[str, float, dict[str, str]]] = []
        self.errors: list[tuple[str, dict[str, str]]] = []

    def _clean(self, attrs: dict[str, str] | None) -> dict[str, str]:
        if not attrs:
            return {}
        if not self._redact:
            return dict(attrs)
        return {k: str(v) for k, v in redact_mapping(attrs).items()}

    @contextmanager
    def start_span(self, name: str, attributes: dict[str, str] | None = None) -> Iterator[None]:
        cleaned = self._clean(attributes)
        t0 = time.perf_counter()
        err_name: str | None = None
        try:
            yield
        except Exception as exc:
            err_name = type(exc).__name__
            raise
        finally:
            duration_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            with self._lock:
                self.spans.append(
                    RecordedSpan(
                        name=name,
                        attributes=cleaned,
                        duration_ms=duration_ms,
                        error_type=err_name,
                    )
                )

    def record_metric(
        self,
        name: str,
        value: float,
        tags: dict[str, str] | None = None,
    ) -> None:
        with self._lock:
            self.metrics.append((name, value, self._clean(tags)))

    def record_error(self, error: Exception, context: dict[str, str] | None = None) -> None:
        with self._lock:
            self.errors.append((type(error).__name__, self._clean(context)))


class ResilientTelemetry:
    """Wraps any ``TelemetryPort`` so observability outages never crash extraction jobs."""

    def __init__(self, delegate: TelemetryPort) -> None:
        self._delegate = delegate
        self._lock = threading.Lock()
        self._dropped_events = 0

    @property
    def dropped_events(self) -> int:
        with self._lock:
            return self._dropped_events

    def _inc_dropped(self) -> None:
        with self._lock:
            self._dropped_events += 1

    @contextmanager
    def start_span(self, name: str, attributes: dict[str, str] | None = None) -> Iterator[None]:
        try:
            ctx = self._delegate.start_span(name, attributes)
            ctx.__enter__()
        except Exception:  # noqa: BLE001 — telemetry failure must never break pipeline
            self._inc_dropped()
            yield
            return

        exc_info: tuple[type[BaseException] | None, BaseException | None, object | None] = (
            None,
            None,
            None,
        )
        try:
            yield
        except BaseException as exc:
            exc_info = (type(exc), exc, exc.__traceback__)
            raise
        finally:
            try:
                ctx.__exit__(exc_info[0], exc_info[1], exc_info[2])  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001 — telemetry failure must never break pipeline
                self._inc_dropped()

    def record_metric(
        self,
        name: str,
        value: float,
        tags: dict[str, str] | None = None,
    ) -> None:
        try:
            self._delegate.record_metric(name, value, tags)
        except Exception:  # noqa: BLE001 — telemetry failure must never break pipeline
            self._inc_dropped()

    def record_error(self, error: Exception, context: dict[str, str] | None = None) -> None:
        try:
            self._delegate.record_error(error, context)
        except Exception:  # noqa: BLE001 — telemetry failure must never break pipeline
            self._inc_dropped()
