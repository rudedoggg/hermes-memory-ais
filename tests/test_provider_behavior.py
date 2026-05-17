"""Behavioral tests for AISMemoryProvider — pre/queue/sync/dispatch
flows with a mocked client.

Smoke tests already cover the surface; this file exercises the
actual logic of prefetch / queue_prefetch handoff, sync_turn payload
shape, tool-call dispatch, and the "tools return JSON errors instead
of raising" contract.
"""

from __future__ import annotations

import json
import threading
from typing import Any
from unittest.mock import Mock

from ais.client import Memory
from ais.identity import HermesAgentRef
from ais.provider import AISMemoryProvider

# ───────────────────────────────────────────────────────────────────────────
# Helpers
# ───────────────────────────────────────────────────────────────────────────


def _wired_provider(*, agent_id: str = "uuid-coder") -> tuple[AISMemoryProvider, Mock]:
    """Build a provider with a fake client + a resolved agent_ref bypassing
    initialize(). This lets each test focus on one method.
    """
    provider = AISMemoryProvider()
    client = Mock()
    provider._client = client  # type: ignore[assignment]
    provider._agent_ref = HermesAgentRef(  # type: ignore[assignment]
        agent_id=agent_id, profile_name="coder", full_name="hermes:coder"
    )
    return provider, client


def _wait_for_workers(provider: AISMemoryProvider, timeout: float = 2.0) -> None:
    """Join every background thread the provider spawned for this test."""
    with provider._worker_lock:  # type: ignore[attr-defined]
        workers = list(provider._workers)  # type: ignore[attr-defined]
    for w in workers:
        if isinstance(w, threading.Thread):
            w.join(timeout=timeout)


# ───────────────────────────────────────────────────────────────────────────
# queue_prefetch → prefetch handoff
# ───────────────────────────────────────────────────────────────────────────


def test_queue_prefetch_then_prefetch_returns_formatted_results() -> None:
    provider, client = _wired_provider()
    client.recall.return_value = [
        Memory(id="m1", content="user likes Python", type="fact", importance=0.9),
        Memory(id="m2", content="standup at 10am", type="context", importance=0.4),
    ]

    provider.queue_prefetch("any query")
    _wait_for_workers(provider)

    out = provider.prefetch("any query")
    assert "AIS Memory" in out
    assert "user likes Python" in out
    assert "standup at 10am" in out

    # Consume-once: second prefetch sees empty.
    assert provider.prefetch("any query") == ""


def test_queue_prefetch_no_op_when_uninitialized() -> None:
    provider = AISMemoryProvider()
    provider.queue_prefetch("anything")
    _wait_for_workers(provider)
    assert provider.prefetch("anything") == ""


def test_queue_prefetch_swallows_recall_failure() -> None:
    provider, client = _wired_provider()
    client.recall.side_effect = RuntimeError("AIS exploded")

    provider.queue_prefetch("anything")
    _wait_for_workers(provider)

    # No raise, no stored result.
    assert provider.prefetch("anything") == ""


# ───────────────────────────────────────────────────────────────────────────
# sync_turn payload shape
# ───────────────────────────────────────────────────────────────────────────


def test_sync_turn_posts_conversation_memory_with_metadata() -> None:
    provider, client = _wired_provider()
    client.remember.return_value = Memory(id="m1", content="x", type="event", importance=0.5)

    provider.sync_turn("hi", "hello", session_id="sess-1")
    _wait_for_workers(provider)

    client.remember.assert_called_once()
    _, kwargs = client.remember.call_args
    assert kwargs["memory_type"] == "event"
    assert "hi" in kwargs["content"]
    assert "hello" in kwargs["content"]
    metadata: dict[str, Any] = kwargs["metadata"]
    assert metadata["source"] == "hermes-memory-plugin"
    assert metadata["profile"] == "coder"
    assert metadata["sessionId"] == "sess-1"


def test_sync_turn_skipped_when_both_empty() -> None:
    provider, client = _wired_provider()
    provider.sync_turn("", "")
    _wait_for_workers(provider)
    client.remember.assert_not_called()


def test_sync_turn_no_op_when_uninitialized() -> None:
    provider = AISMemoryProvider()
    provider.sync_turn("hi", "hello")  # must not raise
    _wait_for_workers(provider)


# ───────────────────────────────────────────────────────────────────────────
# handle_tool_call dispatch
# ───────────────────────────────────────────────────────────────────────────


def test_tool_recall_returns_structured_results() -> None:
    provider, client = _wired_provider()
    client.recall.return_value = [
        Memory(id="m1", content="hi", type="fact", importance=0.8),
    ]

    raw = provider.handle_tool_call("ais_recall", {"query": "anything"})
    payload = json.loads(raw)
    assert payload["ok"] is True
    assert payload["count"] == 1
    assert payload["memories"][0]["id"] == "m1"


def test_tool_recall_validates_required_query() -> None:
    provider, _client = _wired_provider()
    raw = provider.handle_tool_call("ais_recall", {})
    payload = json.loads(raw)
    assert payload["ok"] is False
    assert "query is required" in payload["error"]


def test_tool_remember_validates_required_content() -> None:
    provider, _client = _wired_provider()
    raw = provider.handle_tool_call("ais_remember", {})
    payload = json.loads(raw)
    assert payload["ok"] is False
    assert "content is required" in payload["error"]


def test_tool_remember_breaker_open_surfaces_as_json_error() -> None:
    provider, client = _wired_provider()
    client.remember.return_value = None  # client signals breaker-open this way

    raw = provider.handle_tool_call("ais_remember", {"content": "anything"})
    payload = json.loads(raw)
    assert payload["ok"] is False
    assert "circuit breaker" in payload["error"]


def test_tool_full_context_surfaces_None_as_json_error() -> None:
    provider, client = _wired_provider()
    client.full_context.return_value = None

    raw = provider.handle_tool_call("ais_full_context", {})
    payload = json.loads(raw)
    assert payload["ok"] is False


def test_tool_dream_surfaces_None_as_json_error() -> None:
    provider, client = _wired_provider()
    client.dream.return_value = None

    raw = provider.handle_tool_call("ais_dream", {})
    payload = json.loads(raw)
    assert payload["ok"] is False


def test_unknown_tool_returns_structured_error() -> None:
    provider, _client = _wired_provider()
    raw = provider.handle_tool_call("not_a_real_tool", {})
    payload = json.loads(raw)
    assert payload["ok"] is False
    assert "Unknown tool" in payload["error"]


def test_tool_exception_becomes_json_error_not_raise() -> None:
    provider, client = _wired_provider()
    client.recall.side_effect = RuntimeError("AIS down")

    raw = provider.handle_tool_call("ais_recall", {"query": "x"})
    payload = json.loads(raw)
    assert payload["ok"] is False
    assert "AIS down" in payload["error"]


# ───────────────────────────────────────────────────────────────────────────
# on_session_end → dream
# ───────────────────────────────────────────────────────────────────────────


def test_on_session_end_fires_dream_daemon() -> None:
    provider, client = _wired_provider()
    provider.on_session_end([{"role": "user", "content": "hi"}])
    _wait_for_workers(provider)
    client.dream.assert_called_once_with("uuid-coder")


def test_on_session_end_swallows_dream_failure() -> None:
    provider, client = _wired_provider()
    client.dream.side_effect = RuntimeError("dream broken")
    provider.on_session_end([])
    _wait_for_workers(provider)  # must not raise


def test_on_session_end_no_op_when_uninitialized() -> None:
    provider = AISMemoryProvider()
    provider.on_session_end([])  # must not raise
    _wait_for_workers(provider)


# ───────────────────────────────────────────────────────────────────────────
# lifecycle
# ───────────────────────────────────────────────────────────────────────────


def test_on_turn_start_updates_counter() -> None:
    provider, _client = _wired_provider()
    provider.on_turn_start(7, "")
    assert provider._turn_counter == 7  # type: ignore[attr-defined]


def test_on_session_switch_updates_session_state() -> None:
    provider, _client = _wired_provider()
    provider.on_session_switch("new-session", parent_session_id="old-session")
    assert provider._session_id == "new-session"  # type: ignore[attr-defined]
    assert provider._parent_session_id == "old-session"  # type: ignore[attr-defined]


def test_on_session_switch_reset_clears_turn_counter() -> None:
    provider, _client = _wired_provider()
    provider.on_turn_start(5, "")
    assert provider._turn_counter == 5  # type: ignore[attr-defined]
    provider.on_session_switch("new-session", reset=True)
    assert provider._turn_counter == 0  # type: ignore[attr-defined]


def test_shutdown_joins_workers_and_closes_client() -> None:
    provider, client = _wired_provider()
    # Make recall return an empty list so the spawned worker exits
    # cleanly. Without this, Mock.recall returns a Mock and the worker
    # raises TypeError trying to iterate — caught by our `except`, but
    # pytest surfaces it as an unhandled-thread-exception warning.
    client.recall.return_value = []
    # Spawn a worker so shutdown has something to join.
    provider.queue_prefetch("x")
    provider.shutdown()
    client.close.assert_called_once()
    # workers cleared after join.
    assert provider._workers == []  # type: ignore[attr-defined]


# ───────────────────────────────────────────────────────────────────────────
# system_prompt_block
# ───────────────────────────────────────────────────────────────────────────


def test_system_prompt_block_empty_when_uninitialized() -> None:
    provider = AISMemoryProvider()
    assert provider.system_prompt_block() == ""


def test_system_prompt_block_includes_profile_name_when_initialized() -> None:
    provider, _client = _wired_provider()
    block = provider.system_prompt_block()
    assert "AIS Memory" in block
    assert "coder" in block


# ───────────────────────────────────────────────────────────────────────────
# tool schemas
# ───────────────────────────────────────────────────────────────────────────


def test_each_tool_schema_has_name_description_parameters() -> None:
    schemas = AISMemoryProvider().get_tool_schemas()
    for schema in schemas:
        assert isinstance(schema["name"], str)
        assert isinstance(schema["description"], str)
        assert schema["parameters"]["type"] == "object"


def test_recall_schema_requires_query() -> None:
    schemas = AISMemoryProvider().get_tool_schemas()
    recall = next(s for s in schemas if s["name"] == "ais_recall")
    assert "query" in recall["parameters"]["required"]


def test_remember_schema_requires_content() -> None:
    schemas = AISMemoryProvider().get_tool_schemas()
    remember = next(s for s in schemas if s["name"] == "ais_remember")
    assert "content" in remember["parameters"]["required"]


# ───────────────────────────────────────────────────────────────────────────
# get_config_schema / save_config
# ───────────────────────────────────────────────────────────────────────────


def test_config_schema_requires_user_did() -> None:
    schema = AISMemoryProvider().get_config_schema()
    fields = {f["key"]: f for f in schema}
    assert fields["user_did"]["required"] is True
    assert fields["domain"]["required"] is False
    assert fields["telemetry"]["default"] == "false"  # opt-in per PM decision 5


def test_save_config_merges_into_existing_file(tmp_path: Any) -> None:
    home = tmp_path / "hermes"
    home.mkdir()
    existing = {"old_field": "preserved"}
    (home / "ais.json").write_text(json.dumps(existing))

    provider = AISMemoryProvider()
    provider.save_config({"user_did": "did:web:test"}, str(home))

    written: dict[str, Any] = json.loads((home / "ais.json").read_text())
    assert written["old_field"] == "preserved"
    assert written["user_did"] == "did:web:test"


def test_save_config_creates_file_if_absent(tmp_path: Any) -> None:
    home = tmp_path / "hermes"
    home.mkdir()
    provider = AISMemoryProvider()
    provider.save_config({"domain": "staging.example.com"}, str(home))
    written: dict[str, Any] = json.loads((home / "ais.json").read_text())
    assert written == {"domain": "staging.example.com"}
