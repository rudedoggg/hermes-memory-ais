"""Phase 0 smoke tests — minimum coverage so CI has something to run.

These tests prove the package metadata + import shape work. Real
provider behavior lands in Phase 1 and brings its own test suite.
"""

import pytest

import ais


def test_version_is_present() -> None:
    assert isinstance(ais.__version__, str)
    assert ais.__version__ == "0.1.0"


def test_register_memory_provider_raises_in_phase_0() -> None:
    # Phase 0: the entry point is wired but raises to make it explicit
    # that no implementation has shipped yet. This test will be replaced
    # in Phase 1 with one that asserts the returned instance is an
    # ``AISMemoryProvider`` subclassing the MemoryProvider ABC.
    with pytest.raises(ImportError, match="Phase 0"):
        ais.register_memory_provider()
