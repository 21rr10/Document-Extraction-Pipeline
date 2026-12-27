"""Provider circuit breaker preventing cascading failures during outages."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from enum import StrEnum

from docpipe.domain.errors import ExtractionError


class CircuitState(StrEnum):
    """Standard 3-state circuit breaker lifecycle."""

    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreaker:
    """Opens after ``failure_threshold`` consecutive failures with cooldown."""

    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float = 60.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._failure_threshold = failure_threshold
        self._recovery_timeout = recovery_timeout_seconds
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._state = CircuitState.CLOSED
        self._consecutive_failures = 0
        self._opened_at: float | None = None

    @property
    def state(self) -> CircuitState:
        with self._lock:
            self._maybe_half_open()
            return self._state

    def _maybe_half_open(self) -> None:
        if (
            self._state == CircuitState.OPEN
            and self._opened_at is not None
            and (self._clock() - self._opened_at) >= self._recovery_timeout
        ):
            self._state = CircuitState.HALF_OPEN

    def before_call(self) -> None:
        """Raise ``ExtractionError`` if the circuit is currently OPEN."""
        with self._lock:
            self._maybe_half_open()
            if self._state == CircuitState.OPEN:
                raise ExtractionError(
                    "LLM provider circuit breaker is OPEN; skipping call.",
                    context={"circuit_state": self._state.value},
                )

    def record_success(self) -> None:
        """Reset failure count and close the circuit."""
        with self._lock:
            self._consecutive_failures = 0
            self._opened_at = None
            self._state = CircuitState.CLOSED

    def record_failure(self) -> None:
        """Increment failure counter and open circuit if threshold is reached."""
        with self._lock:
            self._consecutive_failures += 1
            if (
                self._state == CircuitState.HALF_OPEN
                or self._consecutive_failures >= self._failure_threshold
            ):
                self._state = CircuitState.OPEN
                self._opened_at = self._clock()
