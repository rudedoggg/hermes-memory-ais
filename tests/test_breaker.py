"""Tests for ``ais.breaker`` — process-local circuit breaker."""

from __future__ import annotations

import time

import pytest

from ais.breaker import CircuitBreaker


def test_starts_closed() -> None:
    breaker = CircuitBreaker(threshold=3)
    assert breaker.is_open() is False
    assert breaker.consecutive_failures == 0


def test_trips_after_threshold_failures() -> None:
    breaker = CircuitBreaker(threshold=3, cooldown_seconds=60.0)
    for _ in range(2):
        breaker.record_failure()
    assert breaker.is_open() is False  # below threshold
    breaker.record_failure()
    assert breaker.is_open() is True  # tripped


def test_success_resets_counter() -> None:
    breaker = CircuitBreaker(threshold=3)
    breaker.record_failure()
    breaker.record_failure()
    breaker.record_success()
    assert breaker.consecutive_failures == 0
    breaker.record_failure()  # one isolated failure shouldn't trip
    assert breaker.is_open() is False


def test_cooldown_auto_recloses() -> None:
    # Use a tiny cooldown so the test doesn't waste time.
    breaker = CircuitBreaker(threshold=2, cooldown_seconds=0.05)
    breaker.record_failure()
    breaker.record_failure()
    assert breaker.is_open() is True

    time.sleep(0.06)
    assert breaker.is_open() is False
    # And the counter resets so subsequent failures need to re-accumulate.
    assert breaker.consecutive_failures == 0


def test_rejects_invalid_threshold() -> None:
    with pytest.raises(ValueError):
        CircuitBreaker(threshold=0)


def test_rejects_invalid_cooldown() -> None:
    with pytest.raises(ValueError):
        CircuitBreaker(cooldown_seconds=0.0)
