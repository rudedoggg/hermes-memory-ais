"""End-to-end dogfood smoke for hermes-memory-ais.

Spins up an AISMemoryProvider as Hermes would, drives one full
turn cycle against the *real* AIS service, then reports what
happened. No mocks — this is meant to catch wire-protocol drift
between our plugin and prod AIS.

Invoked by ``scripts/dogfood.sh``; not part of the test suite (we
don't want CI to hit prod AIS on every PR).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from ais.provider import AISMemoryProvider


def _print(label: str, msg: str = "", *, ok: bool | None = None) -> None:
    if ok is True:
        marker = "✓"
    elif ok is False:
        marker = "✗"
    else:
        marker = "·"
    print(f"  {marker} {label:<32} {msg}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="AIS Hermes plugin dogfood smoke test")
    parser.add_argument(
        "--hermes-home",
        required=True,
        help="Path to a $HERMES_HOME directory containing ais.json",
    )
    args = parser.parse_args()

    hermes_home = Path(args.hermes_home)
    config_path = hermes_home / "ais.json"
    if not config_path.exists():
        print(f"FAIL: no {config_path}", file=sys.stderr)
        return 2

    config: dict[str, object] = json.loads(config_path.read_text())
    user_did = config.get("user_did")
    if not isinstance(user_did, str) or not user_did:
        print("FAIL: ais.json missing user_did", file=sys.stderr)
        return 2

    print("=== AIS Hermes plugin dogfood ===")
    print(f"  hermes_home: {hermes_home}")
    print(f"  user_did:    {user_did}")
    print(f"  domain:      {config.get('domain', 'ais.agentsandswarms.ai')}")
    print()

    provider = AISMemoryProvider()

    _print("is_available()", str(provider.is_available()), ok=provider.is_available())
    if not provider.is_available():
        return 2

    # Simulate the kwargs Hermes would pass on session start.
    profile = "dogfood-test"
    session_id = f"dogfood-{int(time.time())}"
    try:
        provider.initialize(
            session_id,
            hermes_home=str(hermes_home),
            platform="cli",
            agent_context="primary",
            agent_identity=profile,
            agent_workspace="hermes",
            parent_session_id="",
            user_id="dogfood-user",
        )
        _print("initialize()", f"session={session_id} profile={profile}", ok=True)
    except Exception as exc:
        _print("initialize()", f"raised {type(exc).__name__}: {exc}", ok=False)
        return 1

    # Check the resolver populated an agent_ref via eager resolve.
    if provider._agent_ref is None:
        _print("agent_ref", "still None — resolver failed", ok=False)
        return 1
    _print(
        "agent_ref",
        f"agent_id={provider._agent_ref.agent_id[:8]}… name={provider._agent_ref.full_name}",
        ok=True,
    )

    # System prompt block.
    block = provider.system_prompt_block()
    _print("system_prompt_block()", f"{len(block)} chars", ok=bool(block))

    # queue_prefetch -> wait -> prefetch (consume).
    provider.queue_prefetch("anything related to this dogfood session")
    # Wait up to 5s for the background thread.
    deadline = time.time() + 5.0
    pre = ""
    while time.time() < deadline:
        pre = provider.prefetch("")
        if pre:
            break
        time.sleep(0.2)
    _print("queue_prefetch -> prefetch", f"{len(pre)} chars", ok=True)

    # ais_remember tool — store a marker memory we can recall.
    marker = f"dogfood marker {int(time.time())}"
    raw = provider.handle_tool_call(
        "ais_remember",
        {"content": marker, "memory_type": "fact", "importance": 0.5},
    )
    remember_result: dict[str, object] = json.loads(raw)
    _print(
        "tool: ais_remember",
        f"id={remember_result.get('id', 'n/a')[:8]}…",  # type: ignore[index]
        ok=bool(remember_result.get("ok")),
    )

    # ais_recall — does the marker come back?
    raw = provider.handle_tool_call("ais_recall", {"query": "dogfood marker", "limit": 5})
    recall_result: dict[str, object] = json.loads(raw)
    found = any(
        marker in (m.get("content", "") if isinstance(m, dict) else "")
        for m in (recall_result.get("memories") or [])  # type: ignore[arg-type]
    )
    _print(
        "tool: ais_recall",
        f"{recall_result.get('count', 0)} memories; marker {'found' if found else 'NOT found'}",
        ok=bool(recall_result.get("ok")),
    )

    # ais_full_context.
    raw = provider.handle_tool_call("ais_full_context", {})
    full_result: dict[str, object] = json.loads(raw)
    _print("tool: ais_full_context", "", ok=bool(full_result.get("ok")))

    # sync_turn (fire-and-forget; just verify it doesn't raise).
    provider.sync_turn("hello from dogfood", "hi back from dogfood", session_id=session_id)
    _print("sync_turn()", "fired (daemon thread)", ok=True)

    # on_session_end fires a dream.
    provider.on_session_end([{"role": "user", "content": "hi"}])
    _print("on_session_end()", "fired dream", ok=True)

    # Clean shutdown.
    provider.shutdown()
    _print("shutdown()", "workers joined; client closed", ok=True)

    print()
    print("Dogfood complete. Inspect the marker memory in your AIS account:")
    print(f"  marker = {marker!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
