"""Hermes-scoped agent identity resolution.

Per PM decision 1 (2026-05-13): the plugin uses a per-profile AIS agent
mapping, BUT scoped to Hermes-only context. Implementation:

- Naming convention: ``hermes:<profile_name>`` (e.g. ``hermes:coder``).
- Metadata: ``managedBy = "hermes-memory-plugin"`` so direct-API
  consumers (admin dashboard, memory browser) can filter these out of
  normal agent listings.
- Lazy creation on first ``initialize()`` — idempotent. Two Hermes
  users running the same profile under different AIS tenants get
  separate agents (tenant isolation honored).
- Cache the resolved ``agent_id`` per-process so we don't re-query
  on every turn.

Phase 1: surface and types. Server roundtrip (``client.resolve_or_create_agent``)
is stubbed and lands in Phase 2.
"""

from __future__ import annotations

from dataclasses import dataclass
from threading import Lock
from typing import Final

from ais.client import AISClient

HERMES_AGENT_NAME_PREFIX: Final[str] = "hermes:"
"""Prefix applied to AIS agent names so Hermes-managed agents are
visually distinct in dashboards and listings.
"""

HERMES_MANAGED_BY: Final[str] = "hermes-memory-plugin"
"""Marker stored in agent metadata.managedBy to flag Hermes-managed
agents. Direct-API consumers SHOULD filter on this when presenting a
user's "normal" agents.
"""


@dataclass(frozen=True, slots=True)
class HermesAgentRef:
    """A resolved AIS agent corresponding to one Hermes profile."""

    agent_id: str
    """The AIS UUID for the agent."""

    profile_name: str
    """The Hermes profile name (e.g. ``coder``) — without the prefix."""

    full_name: str
    """The AIS agent name as stored (``hermes:<profile>``)."""


def hermes_agent_name(profile_name: str) -> str:
    """Apply the prefix policy. Pure function so it's easy to test."""
    if not profile_name:
        raise ValueError("profile_name must be non-empty")
    if profile_name.startswith(HERMES_AGENT_NAME_PREFIX):
        raise ValueError(
            f"profile_name should not include the {HERMES_AGENT_NAME_PREFIX!r} prefix; "
            "pass the raw profile name and the helper adds it"
        )
    return f"{HERMES_AGENT_NAME_PREFIX}{profile_name}"


class HermesIdentityResolver:
    """Per-process cache of profile_name → AIS agent_id.

    Thread-safe so concurrent recall/remember calls don't race the
    lookup-or-create roundtrip on a cold cache.
    """

    def __init__(self, client: AISClient) -> None:
        self._client = client
        self._cache: dict[str, HermesAgentRef] = {}
        self._lock = Lock()

    def resolve(self, profile_name: str) -> HermesAgentRef:
        """Return the AIS agent reference for ``profile_name``, creating
        the agent on the server if it doesn't exist yet. Cached per
        process.

        Phase 1: stubs the server call. Phase 2 wires the actual
        ``client.resolve_or_create_agent`` invocation.
        """
        with self._lock:
            cached = self._cache.get(profile_name)
            if cached is not None:
                return cached

            full_name = hermes_agent_name(profile_name)
            agent_id = self._client.resolve_or_create_agent(
                name=full_name,
                metadata={"managedBy": HERMES_MANAGED_BY, "profile": profile_name},
            )
            ref = HermesAgentRef(
                agent_id=agent_id,
                profile_name=profile_name,
                full_name=full_name,
            )
            self._cache[profile_name] = ref
            return ref

    def clear(self) -> None:
        """Drop the cache. Used by ``on_session_switch(reset=True)``."""
        with self._lock:
            self._cache.clear()


__all__ = [
    "HERMES_AGENT_NAME_PREFIX",
    "HERMES_MANAGED_BY",
    "HermesAgentRef",
    "HermesIdentityResolver",
    "hermes_agent_name",
]
