"""Smoke tests — package shape + basic ABC compliance.

Real provider behavior (recall / remember / dream) lands in Phase 2
and ships its own test files. This file just guards regressions in
the public surface.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import ais
from ais import identity, provider


def test_version_is_present() -> None:
    assert isinstance(ais.__version__, str)
    assert ais.__version__ == "0.1.0"


def test_register_memory_provider_returns_instance() -> None:
    inst = ais.register_memory_provider()
    assert isinstance(inst, provider.AISMemoryProvider)
    assert inst.name == "ais"


def test_provider_has_required_abc_methods() -> None:
    inst = provider.AISMemoryProvider()
    # The 4 ABC-required methods + the 4 lifecycle hooks we override.
    for method in (
        "name",
        "is_available",
        "initialize",
        "get_tool_schemas",
        "prefetch",
        "queue_prefetch",
        "sync_turn",
        "handle_tool_call",
        "shutdown",
        "on_turn_start",
        "on_session_end",
        "on_session_switch",
        "get_config_schema",
        "save_config",
    ):
        assert hasattr(inst, method), f"missing required method: {method}"


def test_tool_schemas_exposes_four_tools() -> None:
    schemas = provider.AISMemoryProvider().get_tool_schemas()
    names = {schema["name"] for schema in schemas}
    assert names == {"ais_recall", "ais_remember", "ais_full_context", "ais_dream"}


def test_handle_tool_call_returns_ok_false_when_uninitialized() -> None:
    # No initialize() call → no client → dispatcher should return a
    # structured error rather than raise. This is the guard that keeps
    # an unconfigured plugin from blowing up an LLM turn.
    inst = provider.AISMemoryProvider()
    raw = inst.handle_tool_call("ais_recall", {"query": "anything"})
    payload = json.loads(raw)
    assert payload["ok"] is False
    assert "not initialized" in payload["error"]


def test_is_available_false_when_no_key_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Point HOME at an empty tmp dir so default_keys_dir resolves to
    # something definitely absent.
    monkeypatch.setenv("HOME", str(tmp_path))
    inst = provider.AISMemoryProvider()
    assert inst.is_available() is False


def test_hermes_agent_name_helper() -> None:
    assert identity.hermes_agent_name("coder") == "hermes:coder"
    assert identity.hermes_agent_name("writer-bot") == "hermes:writer-bot"

    with pytest.raises(ValueError):
        identity.hermes_agent_name("")
    with pytest.raises(ValueError):
        # Reject double-prefix to catch caller bugs early.
        identity.hermes_agent_name("hermes:coder")
