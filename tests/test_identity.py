"""Tests for ``ais.identity`` — Hermes-scoped agent resolution."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import pytest

from ais.identity import (
    HERMES_AGENT_NAME_PREFIX,
    HERMES_MANAGED_BY,
    HermesAgentRef,
    HermesIdentityResolver,
    hermes_agent_name,
)

# ───────────────────────────────────────────────────────────────────────────
# hermes_agent_name policy
# ───────────────────────────────────────────────────────────────────────────


def test_prefix_is_applied() -> None:
    assert hermes_agent_name("coder") == f"{HERMES_AGENT_NAME_PREFIX}coder"
    assert hermes_agent_name("writer-bot") == "hermes:writer-bot"
    assert hermes_agent_name("Data") == "hermes:Data"  # preserves case


def test_empty_profile_rejected() -> None:
    with pytest.raises(ValueError, match="non-empty"):
        hermes_agent_name("")


def test_double_prefix_rejected() -> None:
    """Catches caller bugs that pre-apply the prefix."""
    with pytest.raises(ValueError, match="should not include"):
        hermes_agent_name("hermes:coder")


# ───────────────────────────────────────────────────────────────────────────
# HermesIdentityResolver
# ───────────────────────────────────────────────────────────────────────────


def _mock_client(*, agent_id: str = "uuid-1") -> Any:
    """Build a Mock with the one method HermesIdentityResolver consumes."""
    client = Mock()
    client.resolve_or_create_agent.return_value = agent_id
    return client


def test_resolver_caches_first_lookup() -> None:
    client = _mock_client(agent_id="uuid-coder")
    resolver = HermesIdentityResolver(client)

    first = resolver.resolve("coder")
    second = resolver.resolve("coder")

    # Same ref reference returned (cache hit).
    assert first is second
    assert first.agent_id == "uuid-coder"
    assert first.profile_name == "coder"
    assert first.full_name == "hermes:coder"
    # One roundtrip total.
    assert client.resolve_or_create_agent.call_count == 1


def test_resolver_separate_cache_per_profile() -> None:
    client = Mock()
    client.resolve_or_create_agent.side_effect = ["uuid-coder", "uuid-writer"]
    resolver = HermesIdentityResolver(client)

    coder = resolver.resolve("coder")
    writer = resolver.resolve("writer")

    assert coder.agent_id == "uuid-coder"
    assert writer.agent_id == "uuid-writer"
    assert client.resolve_or_create_agent.call_count == 2


def test_resolver_passes_managed_by_metadata() -> None:
    client = _mock_client()
    resolver = HermesIdentityResolver(client)
    resolver.resolve("coder")

    client.resolve_or_create_agent.assert_called_once_with(
        name="hermes:coder",
        metadata={"managedBy": HERMES_MANAGED_BY, "profile": "coder"},
    )


def test_resolver_clear_drops_cache() -> None:
    client = _mock_client()
    resolver = HermesIdentityResolver(client)
    resolver.resolve("coder")
    resolver.clear()
    resolver.resolve("coder")
    # Re-resolved after clear → two roundtrips.
    assert client.resolve_or_create_agent.call_count == 2


def test_resolver_returns_hermes_agent_ref_dataclass() -> None:
    client = _mock_client(agent_id="uuid-x")
    resolver = HermesIdentityResolver(client)
    ref = resolver.resolve("coder")
    assert isinstance(ref, HermesAgentRef)
