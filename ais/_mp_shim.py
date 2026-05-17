"""Stub of ``agent.memory_provider.MemoryProvider`` for non-Hermes envs.

When this plugin imports inside Hermes-agent, ``agent.memory_provider``
is resolvable on Hermes's Python path and we use the real ABC. In CI,
local development, and any standalone install where Hermes isn't a
dependency, the import falls back to this shim — a minimal abstract
base whose method signatures mirror the real one.

Why a shim instead of pinning ``hermes-agent`` as a dev dep:
- hermes-agent is a heavy install (transformers, supabase-py, etc.)
- it makes our CI matrix run faster
- the shim drift is bounded: structural mismatch between this and the
  real ABC fails at runtime under Hermes with a clear TypeError

Update this shim when ``packages/agent-identity-service`` or the
upstream hermes-agent repo bumps its ABC.

Reference snapshot from upstream:
https://github.com/NousResearch/hermes-agent/blob/main/agent/memory_provider.py
(see plugin design doc for the version we last synced against)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class MemoryProvider(ABC):
    """Abstract base class shim — same surface as hermes-agent's real one."""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def is_available(self) -> bool: ...

    @abstractmethod
    def initialize(self, session_id: str, **kwargs: Any) -> None: ...

    @abstractmethod
    def get_tool_schemas(self) -> list[dict[str, Any]]: ...

    def system_prompt_block(self) -> str:
        return ""

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        _ = (query, session_id)
        return ""

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        _ = (query, session_id)

    def sync_turn(
        self,
        user_content: str,
        assistant_content: str,
        *,
        session_id: str = "",
    ) -> None:
        _ = (user_content, assistant_content, session_id)

    def handle_tool_call(
        self,
        tool_name: str,
        args: dict[str, Any],
        **kwargs: Any,
    ) -> str:
        _ = (args, kwargs)
        raise NotImplementedError(f"Provider does not handle tool {tool_name}")

    def shutdown(self) -> None:  # noqa: B027 — intentionally optional in the real ABC
        pass

    # Optional hooks ------------------------------------------------------

    def on_turn_start(self, turn_number: int, message: str, **kwargs: Any) -> None:
        _ = (turn_number, message, kwargs)

    def on_session_end(self, messages: list[dict[str, Any]]) -> None:
        _ = messages

    def on_session_switch(
        self,
        new_session_id: str,
        *,
        parent_session_id: str = "",
        reset: bool = False,
        **kwargs: Any,
    ) -> None:
        _ = (new_session_id, parent_session_id, reset, kwargs)

    def on_pre_compress(self, messages: list[dict[str, Any]]) -> str:
        _ = messages
        return ""

    def on_delegation(
        self,
        task: str,
        result: str,
        *,
        child_session_id: str = "",
        **kwargs: Any,
    ) -> None:
        _ = (task, result, child_session_id, kwargs)

    def get_config_schema(self) -> list[dict[str, Any]]:
        return []

    def save_config(self, values: dict[str, Any], hermes_home: str) -> None:
        _ = (values, hermes_home)

    def on_memory_write(
        self,
        action: str,
        target: str,
        content: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        _ = (action, target, content, metadata)
