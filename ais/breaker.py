"""Circuit breaker — gates outbound AIS calls when the service is misbehaving.

Mirrors the pattern used by the bundled ``mem0`` plugin in hermes-agent
(``plugins/memory/mem0/__init__.py``): after N consecutive failures the
breaker trips and rejects calls for a cooldown window. Any success in
the closed state resets the counter.

This is critical for AIS specifically because the service has had real
outages on our watch (see Data memory 299c0719 — 8-hour pg-pool
exhaustion 2026-04-25/26). A bare ``httpx`` client would spin on every
prefetch + sync_turn during the outage, accumulating threads and
timeouts. The breaker keeps the plugin quiet during outages and lets
the next call retry after the cooldown elapses.

The breaker is process-local and thread-safe. It does NOT serialize
with retries or backoff — those are the caller's responsibility.
"""

from __future__ import annotations

import logging
import time
from threading import Lock
from typing import Final

logger = logging.getLogger(__name__)


DEFAULT_THRESHOLD: Final[int] = 3
"""Consecutive failures that trip the breaker."""

DEFAULT_COOLDOWN_SECONDS: Final[float] = 60.0
"""How long the breaker stays open before allowing a probe call."""


class CircuitBreaker:
    """A simple consecutive-failures breaker.

    Usage::

        breaker = CircuitBreaker()
        if breaker.is_open():
            return cached_or_empty
        try:
            result = do_call()
        except Exception:
            breaker.record_failure()
            raise
        breaker.record_success()
        return result
    """

    def __init__(
        self,
        *,
        threshold: int = DEFAULT_THRESHOLD,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        name: str = "ais",
    ) -> None:
        if threshold < 1:
            raise ValueError("threshold must be at least 1")
        if cooldown_seconds <= 0:
            raise ValueError("cooldown_seconds must be positive")
        self._threshold = threshold
        self._cooldown_seconds = cooldown_seconds
        self._name = name
        self._lock = Lock()
        self._consecutive_failures = 0
        self._open_until: float = 0.0

    def is_open(self) -> bool:
        """Return ``True`` if calls should be skipped right now.

        After ``cooldown_seconds`` elapses the breaker auto-closes
        (resets the counter to zero) so the next call can probe the
        service.
        """
        with self._lock:
            if self._consecutive_failures < self._threshold:
                return False
            if time.monotonic() >= self._open_until:
                # Cooldown expired — close the breaker so the next call
                # can probe the service.
                self._consecutive_failures = 0
                self._open_until = 0.0
                return False
            return True

    def record_success(self) -> None:
        """Reset the failure counter after a successful call."""
        with self._lock:
            self._consecutive_failures = 0
            self._open_until = 0.0

    def record_failure(self) -> None:
        """Increment the failure counter. Trips the breaker on threshold."""
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self._threshold:
                self._open_until = time.monotonic() + self._cooldown_seconds
                logger.warning(
                    "circuit breaker %r tripped after %d consecutive failures; "
                    "pausing calls for %.0fs",
                    self._name,
                    self._consecutive_failures,
                    self._cooldown_seconds,
                )

    @property
    def consecutive_failures(self) -> int:
        """Snapshot of the failure counter. Useful for telemetry/tests."""
        with self._lock:
            return self._consecutive_failures
