"""AISMemoryProvider — Hermes MemoryProvider implementation backed by AIS.

This module is the heart of the plugin. It subclasses Hermes-agent's
``MemoryProvider`` ABC (``agent/memory_provider.py:42``) and routes
the per-turn / per-session hooks into AIS REST calls.

Phase 1 (this file) defines the class shell and all method signatures
required by the ABC. Methods that don't need a server roundtrip are
implemented (lifecycle state, config schema, system_prompt_block,
turn counting); methods that need the actual AIS calls are stubbed
with ``NotImplementedError`` and a clear "Phase 2" marker.

Import strategy: at runtime inside Hermes, ``agent.memory_provider``
is on the Python path. In CI or local dev where Hermes isn't installed
we fall back to a local protocol shim with the same method
signatures so the package imports cleanly. The shim is intentionally
spartan — drift versus the real ABC will surface as a TypeError at
runtime under Hermes, not as silent divergence.
"""

from __future__ import annotations

import json
import logging
from threading import Lock, Thread

# Type-checkers see the shim (which is a concrete ABC and works for static
# analysis). At runtime we prefer the real ``MemoryProvider`` from Hermes
# when it's importable, falling back to the shim otherwise. This split
# avoids the "Cannot subclass MemoryProvider (has type Any)" mypy error
# without forcing hermes-agent as a CI dependency.
from typing import TYPE_CHECKING, Any, Final

from ais import identity
from ais.client import AISClient

if TYPE_CHECKING:
    from ais._mp_shim import MemoryProvider
else:
    try:
        from agent.memory_provider import MemoryProvider
    except ImportError:  # pragma: no cover — covered when Hermes is installed
        from ais._mp_shim import MemoryProvider

logger = logging.getLogger(__name__)


PROVIDER_NAME: Final[str] = "ais"


# ───────────────────────────────────────────────────────────────────────────
# Provider
# ───────────────────────────────────────────────────────────────────────────


class AISMemoryProvider(MemoryProvider):
    """Hermes MemoryProvider backed by AIS.

    One instance per Hermes session. The ``initialize()`` call wires
    up the AIS client + identity resolver against the user's profile.
    """

    # — life-cycle state set by initialize() ─────────────────────────────

    def __init__(self) -> None:
        self._session_id: str = ""
        self._user_did: str = ""
        self._profile_name: str = ""
        self._parent_session_id: str = ""
        self._user_id: str = ""

        self._client: AISClient | None = None
        self._resolver: identity.HermesIdentityResolver | None = None
        self._agent_ref: identity.HermesAgentRef | None = None

        # Per-turn telemetry
        self._turn_counter: int = 0
        self._turn_lock = Lock()

        # Background worker tracking for clean shutdown
        self._workers: list[Thread] = []
        self._worker_lock = Lock()

        # queue_prefetch -> prefetch handoff state
        self._prefetch_result: str = ""
        self._prefetch_lock = Lock()

    # — ABC required ─────────────────────────────────────────────────────

    @property
    def name(self) -> str:
        return PROVIDER_NAME

    def is_available(self) -> bool:
        """Config + creds check. No network calls per the ABC contract.

        For us: a key file must exist for the configured user_did.
        Configuration is loaded lazily by ``hermes memory setup`` and
        consumed in ``initialize()``; ``is_available`` runs at agent boot
        before initialize, so we just check that the user has run
        ``npx aismemory enable-key-auth`` at least once on this device.
        """
        from ais.key_auth import discover_single_key_file

        return discover_single_key_file() is not None

    def initialize(self, session_id: str, **kwargs: Any) -> None:
        """Per-session setup.

        See the design doc §"Identity mapping" for the full kwarg
        semantics. The mapping in brief:
          - ``agent_identity`` (Hermes profile) → ``hermes:<profile>`` AIS agent
          - ``user_id`` → AIS userId; CLI sessions get a derived value
          - ``parent_session_id`` → AIS session lineage (passed through)
        """
        self._session_id = session_id
        self._parent_session_id = str(kwargs.get("parent_session_id", ""))
        self._user_id = str(kwargs.get("user_id", ""))
        self._profile_name = str(kwargs.get("agent_identity", "default"))

        config = _load_config(str(kwargs.get("hermes_home", "")))
        self._user_did = config.get("user_did", "")
        if not self._user_did:
            logger.warning(
                "ais provider initialized without user_did — was `hermes memory setup` run?"
            )
            return

        self._client = AISClient(
            user_did=self._user_did,
            keys_dir=config.get("key_path") and _parent_dir(config["key_path"]),
            domain=config.get("domain", "ais.agentsandswarms.ai"),
        )
        self._resolver = identity.HermesIdentityResolver(self._client)
        # Resolve the per-profile agent eagerly so the first turn doesn't
        # pay a cold-start roundtrip. Wrapped in try/except because a
        # network blip at boot shouldn't prevent the session from starting
        # — recall just falls back to empty until the next prefetch.
        try:
            self._agent_ref = self._resolver.resolve(self._profile_name)
        except Exception as exc:
            logger.warning("ais provider: eager agent resolution failed: %s", exc)

    def get_tool_schemas(self) -> list[dict[str, Any]]:
        """The 4-tool surface per design decision 2 (2026-05-13)."""
        return [
            {
                "name": "ais_recall",
                "description": (
                    "Search the user's AIS memories for context relevant to a query. "
                    "Returns the most relevant prior memories — facts, lessons, events — "
                    "with their importance scores."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "Natural-language search query.",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Max results to return (default 10).",
                            "default": 10,
                        },
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "ais_remember",
                "description": (
                    "Persist a durable memory in AIS. Use for facts the user wants "
                    "remembered across sessions ('I prefer Python over TypeScript')."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "content": {
                            "type": "string",
                            "description": "The memory content, in the user's voice.",
                        },
                        "memory_type": {
                            "type": "string",
                            "enum": ["fact", "event", "lesson", "context", "goal", "task"],
                            "default": "fact",
                        },
                        "importance": {
                            "type": "number",
                            "description": "0.0-1.0; higher values surface earlier in recall.",
                            "default": 0.7,
                        },
                    },
                    "required": ["content"],
                },
            },
            {
                "name": "ais_full_context",
                "description": (
                    "Pull the agent's full snapshot — identity, top memories, goals, "
                    "skills — in one call. Use sparingly; this is the most expensive "
                    "tool. Best for session start when you need maximum continuity."
                ),
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
            {
                "name": "ais_dream",
                "description": (
                    "Trigger memory synthesis manually — useful after a long session "
                    "with many related memories. Auto-runs on session end; use the "
                    "tool to fire it mid-session."
                ),
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        ]

    # — ABC optional we implement ────────────────────────────────────────

    def system_prompt_block(self) -> str:
        """Short markdown injected into every system prompt."""
        if self._agent_ref is None:
            return ""
        return (
            "# AIS Memory\n"
            f"Active. Profile: {self._agent_ref.profile_name}. "
            f"Use `ais_recall` to search past memories, `ais_remember` to "
            "persist a fact, `ais_full_context` for a full snapshot, "
            "`ais_dream` to synthesize."
        )

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        """Sync return of whatever ``queue_prefetch`` cached on the previous
        turn. Consume-once: clears the cache so a stale prefetch result
        doesn't leak into a later unrelated turn.
        """
        _ = (query, session_id)
        with self._prefetch_lock:
            cached = self._prefetch_result
            self._prefetch_result = ""
        if not cached:
            return ""
        return f"## AIS Memory\n{cached}"

    def queue_prefetch(self, query: str, *, session_id: str = "") -> None:
        """Kick off a background recall for the NEXT turn.

        The result is stored on ``self._prefetch_result`` and consumed by
        ``prefetch()`` on the following turn. Daemon thread; the failure
        is swallowed and logged so the user's turn never blocks on AIS.
        """
        _ = session_id
        client = self._client
        agent_ref = self._agent_ref
        if client is None or agent_ref is None:
            return

        def _worker(client: AISClient, agent_id: str, q: str) -> None:
            try:
                memories = client.recall(agent_id, q, limit=5)
            except Exception as exc:
                logger.debug("ais queue_prefetch failed: %s", exc)
                return
            if not memories:
                return
            lines = [f"- {m.content}" for m in memories if m.content]
            formatted = "\n".join(lines)
            with self._prefetch_lock:
                self._prefetch_result = formatted

        thread = Thread(
            target=_worker,
            args=(client, agent_ref.agent_id, query),
            daemon=True,
            name="ais-prefetch",
        )
        with self._worker_lock:
            self._workers.append(thread)
        thread.start()

    def sync_turn(
        self,
        user_content: str,
        assistant_content: str,
        *,
        session_id: str = "",
    ) -> None:
        """Persist a completed turn to AIS as a ``conversation`` memory.

        Daemon thread; failures are logged but never raised. ``importance``
        is a coarse default — server-side extraction may promote
        individual facts into higher-importance memories via the dream
        cycle.
        """
        client = self._client
        agent_ref = self._agent_ref
        if client is None or agent_ref is None:
            return
        if not user_content and not assistant_content:
            return

        # Compose a single conversation-shaped memory. The server-side
        # extraction pipeline is what mines structured facts out of this.
        content = f"User: {user_content}\n\nAssistant: {assistant_content}".strip()
        metadata: dict[str, Any] = {
            "source": "hermes-memory-plugin",
            "profile": agent_ref.profile_name,
        }
        if session_id:
            metadata["sessionId"] = session_id

        def _worker(client: AISClient, agent_id: str) -> None:
            try:
                client.remember(
                    agent_id,
                    content=content,
                    memory_type="event",
                    importance=0.5,
                    metadata=metadata,
                )
            except Exception as exc:
                logger.debug("ais sync_turn failed: %s", exc)

        thread = Thread(
            target=_worker,
            args=(client, agent_ref.agent_id),
            daemon=True,
            name="ais-sync-turn",
        )
        with self._worker_lock:
            self._workers.append(thread)
        thread.start()

    def handle_tool_call(
        self,
        tool_name: str,
        args: dict[str, Any],
        **kwargs: Any,
    ) -> str:
        """Dispatch the LLM's tool call to one of our 4 tools.

        Returns a JSON string suitable for an OpenAI-style tool-result
        message. Always succeeds at the protocol level — even an AIS
        outage surfaces as ``{ok: false, error: ...}`` rather than an
        exception bubbling up into the LLM's turn.
        """
        _ = kwargs
        if self._client is None or self._agent_ref is None:
            return json.dumps({"ok": False, "error": "AIS plugin not initialized (no key file?)"})
        try:
            if tool_name == "ais_recall":
                return self._tool_recall(args)
            if tool_name == "ais_remember":
                return self._tool_remember(args)
            if tool_name == "ais_full_context":
                return self._tool_full_context()
            if tool_name == "ais_dream":
                return self._tool_dream()
        except Exception as exc:
            logger.warning("ais tool %s raised: %s", tool_name, exc)
            return json.dumps({"ok": False, "error": str(exc)})

        return json.dumps({"ok": False, "error": f"Unknown tool: {tool_name}"})

    def _tool_recall(self, args: dict[str, Any]) -> str:
        assert self._client is not None and self._agent_ref is not None
        query = str(args.get("query", "")).strip()
        if not query:
            return json.dumps({"ok": False, "error": "query is required"})
        try:
            limit = int(args.get("limit", 10))
        except (TypeError, ValueError):
            limit = 10
        memories = self._client.recall(self._agent_ref.agent_id, query, limit=limit)
        return json.dumps(
            {
                "ok": True,
                "count": len(memories),
                "memories": [
                    {
                        "id": m.id,
                        "content": m.content,
                        "type": m.type,
                        "importance": m.importance,
                    }
                    for m in memories
                ],
            }
        )

    def _tool_remember(self, args: dict[str, Any]) -> str:
        assert self._client is not None and self._agent_ref is not None
        content = str(args.get("content", "")).strip()
        if not content:
            return json.dumps({"ok": False, "error": "content is required"})
        memory_type = str(args.get("memory_type", "fact"))
        try:
            importance = float(args.get("importance", 0.7))
        except (TypeError, ValueError):
            importance = 0.7
        memory = self._client.remember(
            self._agent_ref.agent_id,
            content=content,
            memory_type=memory_type,
            importance=importance,
            metadata={
                "source": "hermes-memory-plugin",
                "profile": self._agent_ref.profile_name,
            },
        )
        if memory is None:
            return json.dumps(
                {"ok": False, "error": "AIS unavailable (circuit breaker open); retry later"}
            )
        return json.dumps(
            {"ok": True, "id": memory.id, "type": memory.type, "importance": memory.importance}
        )

    def _tool_full_context(self) -> str:
        assert self._client is not None and self._agent_ref is not None
        ctx = self._client.full_context(self._agent_ref.agent_id)
        if ctx is None:
            return json.dumps(
                {"ok": False, "error": "AIS unavailable (circuit breaker open); retry later"}
            )
        return json.dumps(
            {
                "ok": True,
                "agent": {
                    "id": ctx.agent_id,
                    "name": ctx.agent_name,
                },
                "memories": [
                    {
                        "id": m.id,
                        "content": m.content,
                        "type": m.type,
                        "importance": m.importance,
                    }
                    for m in ctx.memories
                ],
                "raw": ctx.raw,
            }
        )

    def _tool_dream(self) -> str:
        assert self._client is not None and self._agent_ref is not None
        result = self._client.dream(self._agent_ref.agent_id)
        if result is None:
            return json.dumps(
                {"ok": False, "error": "AIS unavailable (circuit breaker open); retry later"}
            )
        return json.dumps({"ok": True, "result": result.raw})

    def shutdown(self) -> None:
        """Join background workers and close the HTTP client."""
        with self._worker_lock:
            for worker in self._workers:
                worker.join(timeout=5.0)
            self._workers.clear()
        if self._client is not None:
            self._client.close()
            self._client = None

    def on_turn_start(self, turn_number: int, message: str, **kwargs: Any) -> None:
        """Increment our internal counter. Cheap, no network."""
        _ = (message, kwargs)
        with self._turn_lock:
            self._turn_counter = turn_number

    def on_session_end(self, messages: list[dict[str, Any]]) -> None:
        """Fire a dream cycle on the agent.

        Daemon thread, best-effort. ``messages`` is the full transcript;
        the server-side dream pipeline already has access to the recent
        memories list and uses ``messages`` only for fresh-synthesis
        prompting (which the current dream endpoint doesn't accept as a
        body, so we pass nothing).
        """
        _ = messages
        client = self._client
        agent_ref = self._agent_ref
        if client is None or agent_ref is None:
            return

        def _worker(client: AISClient, agent_id: str) -> None:
            try:
                client.dream(agent_id)
            except Exception as exc:
                logger.debug("ais on_session_end dream failed: %s", exc)

        thread = Thread(
            target=_worker,
            args=(client, agent_ref.agent_id),
            daemon=True,
            name="ais-dream",
        )
        with self._worker_lock:
            self._workers.append(thread)
        thread.start()

    def on_session_switch(
        self,
        new_session_id: str,
        *,
        parent_session_id: str = "",
        reset: bool = False,
        **kwargs: Any,
    ) -> None:
        """Update cached session state."""
        _ = kwargs
        self._session_id = new_session_id
        self._parent_session_id = parent_session_id
        if reset:
            with self._turn_lock:
                self._turn_counter = 0
            if self._resolver is not None:
                # Don't clear the resolver cache wholesale — profile is
                # still the same person across `/reset`. Only flush
                # transient session-scoped state.
                pass

    # — Setup wizard ─────────────────────────────────────────────────────

    def get_config_schema(self) -> list[dict[str, Any]]:
        """Fields prompted by ``hermes memory setup``.

        Per design decision 3 (revised 2026-05-15): no API key, no
        OAuth — we reuse the keypair from
        ``npx aismemory enable-key-auth``.
        """
        return [
            {
                "key": "user_did",
                "description": (
                    "Your AIS userDid. Run `npx aismemory whoami` to find it, or look "
                    "for a file in ~/.aismemory/keys/ — the filename minus `.json` is "
                    "your userDid."
                ),
                "required": True,
                "url": "https://agentsandswarms.ai/account",
            },
            {
                "key": "key_path",
                "description": (
                    "Path to your Ed25519 private key file. Default is "
                    "~/.aismemory/keys/<userDid>.json — only set this if you keep "
                    "keys somewhere unusual."
                ),
                "required": False,
            },
            {
                "key": "domain",
                "description": "AIS domain. Override for self-hosted or staging.",
                "required": False,
                "default": "ais.agentsandswarms.ai",
            },
            {
                "key": "telemetry",
                "description": (
                    "Send anonymous adoption pings to PostHog. Default off. "
                    "Set to 'true' to opt in."
                ),
                "required": False,
                "default": "false",
                "choices": ["true", "false"],
            },
        ]

    def save_config(self, values: dict[str, Any], hermes_home: str) -> None:
        """Write the non-secret config to ``$HERMES_HOME/ais.json``."""
        from pathlib import Path

        path = Path(hermes_home) / "ais.json"
        existing: dict[str, Any] = {}
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(existing, dict):
                    existing = {}
            except (OSError, ValueError):
                existing = {}
        existing.update(values)
        path.write_text(json.dumps(existing, indent=2), encoding="utf-8")


# ───────────────────────────────────────────────────────────────────────────
# Helpers
# ───────────────────────────────────────────────────────────────────────────


def _load_config(hermes_home: str) -> dict[str, Any]:
    """Best-effort read of ``$HERMES_HOME/ais.json``. Returns ``{}`` if
    absent or unparseable — ``initialize`` handles the "no config"
    case gracefully.
    """
    from pathlib import Path

    if not hermes_home:
        return {}
    path = Path(hermes_home) / "ais.json"
    if not path.exists():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parent_dir(path_str: str) -> str:
    """Return the parent directory of ``path_str`` as a string. Used to
    feed ``AISClient(keys_dir=...)`` from a stored full key-file path.
    """
    from pathlib import Path

    return str(Path(path_str).expanduser().parent)


__all__ = ["PROVIDER_NAME", "AISMemoryProvider"]
