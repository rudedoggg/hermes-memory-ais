"""HTTP client for the AIS REST API.

Synchronous (not async) by design — Hermes's MemoryProvider ABC is
synchronous-with-background-threads, and the plugin spawns daemon
threads for ``queue_prefetch`` and ``sync_turn``. A blocking httpx
client composes more cleanly with that pattern than an event loop.

Phase 2: all five methods implemented end-to-end. The auth dance
(challenge → sign → did-prove → cached owner JWT) wraps every call;
401 responses invalidate the cached JWT and trigger a one-shot
re-auth so JWT rotation on the server is invisible to callers. A
process-local circuit breaker gates outbound calls during AIS
outages.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from threading import Lock
from typing import Any, Final
from urllib.parse import urlencode

import httpx

from ais import key_auth
from ais.breaker import CircuitBreaker

logger = logging.getLogger(__name__)

DEFAULT_DOMAIN: Final[str] = "ais.agentsandswarms.ai"
DEFAULT_TIMEOUT_SECONDS: Final[float] = 10.0
"""HTTP timeout for AIS calls. Tight by design — recall is on the hot path."""

JWT_REFRESH_MARGIN_SECONDS: Final[int] = 60
"""Refresh the cached owner JWT this many seconds before it expires."""


# ───────────────────────────────────────────────────────────────────────────
# Wire types
# ───────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Memory:
    """One row from ``GET /v1/agents/:id/memory``. Schema fields not used by
    the plugin are accessible via ``raw`` to avoid lossy parsing.
    """

    id: str
    content: str
    type: str
    importance: float
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class FullContext:
    """Response shape of ``GET /v1/agents/:id/full-context``."""

    agent_id: str
    agent_name: str | None
    memories: list[Memory]
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DreamResult:
    """Response shape of ``POST /v1/agents/:id/dream``."""

    success: bool
    raw: dict[str, Any] = field(default_factory=dict)


# ───────────────────────────────────────────────────────────────────────────
# Auth state
# ───────────────────────────────────────────────────────────────────────────


@dataclass
class _CachedToken:
    """In-memory owner JWT cache. Never persisted."""

    token: str
    expires_at: str  # ISO 8601


# ───────────────────────────────────────────────────────────────────────────
# Client
# ───────────────────────────────────────────────────────────────────────────


class AISClient:
    """Synchronous HTTP client for AIS.

    Auth flow is lazy: the first call that needs an owner JWT triggers
    challenge → sign → did-prove. Subsequent calls reuse the cached
    token until it expires or returns 401, at which point we re-run
    the dance silently.

    Outbound calls are gated by a circuit breaker — see ``ais/breaker.py``.
    """

    def __init__(
        self,
        *,
        user_did: str,
        keys_dir: str | None = None,
        domain: str = DEFAULT_DOMAIN,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        http_client: httpx.Client | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self._user_did = user_did
        self._keys_dir = keys_dir
        self._base_url = f"https://{domain}".rstrip("/")
        self._http = http_client or httpx.Client(timeout=timeout)
        self._owns_http = http_client is None
        self._token_lock = Lock()
        self._cached_token: _CachedToken | None = None
        self._breaker = breaker or CircuitBreaker(name="ais")

    # — public API ───────────────────────────────────────────────────────

    def recall(
        self,
        agent_id: str,
        query: str,
        *,
        limit: int = 10,
    ) -> list[Memory]:
        """Search ``agent_id``'s memories for context relevant to ``query``.

        Wraps ``GET /v1/agents/:id/memory?query=...&limit=N``. Returns
        an empty list when the breaker is open (caller treats this as
        "no extra context" rather than failing the turn).
        """
        if self._breaker.is_open():
            return []

        qs = urlencode({"query": query, "limit": str(limit)})
        body = self._request("GET", f"/v1/agents/{agent_id}/memory?{qs}")
        return _parse_memory_list(body)

    def remember(
        self,
        agent_id: str,
        *,
        content: str,
        memory_type: str = "fact",
        importance: float = 0.7,
        metadata: dict[str, Any] | None = None,
    ) -> Memory | None:
        """Persist a memory. Wraps ``POST /v1/agents/:id/memory``.

        Returns ``None`` when the breaker is open (caller is fire-and-
        forget on background threads; losing a turn-capture is
        acceptable during a brownout).
        """
        if self._breaker.is_open():
            return None

        payload: dict[str, Any] = {
            "content": content,
            "type": memory_type,
            "importance": importance,
        }
        if metadata is not None:
            payload["metadata"] = metadata
        body = self._request("POST", f"/v1/agents/{agent_id}/memory", json_body=payload)
        return _parse_memory(body)

    def full_context(self, agent_id: str) -> FullContext | None:
        """Wraps ``GET /v1/agents/:id/full-context``. Returns ``None`` when
        the breaker is open.
        """
        if self._breaker.is_open():
            return None

        body = self._request("GET", f"/v1/agents/{agent_id}/full-context")
        memories = [_parse_memory(m) for m in body.get("recentMemories", []) or []]
        identity = body.get("identity") or {}
        return FullContext(
            agent_id=str(body.get("agentId") or agent_id),
            agent_name=identity.get("name") if isinstance(identity, dict) else None,
            memories=[m for m in memories if m is not None],
            raw=body,
        )

    def dream(self, agent_id: str) -> DreamResult | None:
        """Trigger a synthesis cycle. Wraps ``POST /v1/agents/:id/dream``.

        Returns ``None`` when the breaker is open. Dream is best-effort —
        the plugin fires it from ``on_session_end`` and never blocks the
        user's session waiting for it.
        """
        if self._breaker.is_open():
            return None

        body = self._request("POST", f"/v1/agents/{agent_id}/dream", json_body={})
        return DreamResult(success=True, raw=body)

    def resolve_or_create_agent(
        self,
        *,
        name: str,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        """Idempotent agent lookup-by-name; creates if missing.

        Two roundtrips on first call: GET the listing (filtered to the
        plugin user's ownerId) then POST to create if not found. The
        result is cached at a higher layer (``ais.identity``) so this
        path only runs once per profile per process.

        Raises ``AisApiError`` if both the listing and the create call
        fail. The agent listing endpoint doesn't expose a name filter
        so we paginate client-side; for now we cap at limit=100 which
        is well above any realistic Hermes profile count.
        """
        listing = self._request("GET", f"/v1/agents?ownerId={self._user_did}&limit=100")
        agents = listing.get("agents") or []
        if isinstance(agents, list):
            for agent in agents:
                if isinstance(agent, dict) and agent.get("name") == name:
                    agent_id = agent.get("id")
                    if isinstance(agent_id, str):
                        return agent_id

        created = self._request(
            "POST",
            "/v1/agents",
            json_body={
                "name": name,
                "ownerId": self._user_did,
                "metadata": metadata or {},
            },
        )
        agent_id = created.get("id")
        if not isinstance(agent_id, str):
            raise AisApiError("Agent create succeeded but response missing `id`")
        return agent_id

    def close(self) -> None:
        """Release the underlying HTTP client when we own it."""
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> AISClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # — internal request path ────────────────────────────────────────────

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send an authenticated request and return the unwrapped ``data``.

        Handles:
        - Lazy auth (challenge/prove on first call, cached JWT after)
        - 401 → invalidate cached token + one retry with a fresh JWT
        - Circuit-breaker bookkeeping (success/failure recorded against
          ``self._breaker``)
        """
        url = f"{self._base_url}{path}"
        try:
            response = self._send_with_retry(method, url, json_body)
        except (httpx.HTTPError, AisApiError):
            self._breaker.record_failure()
            raise

        try:
            envelope = _envelope(response, f"{method} {path}")
        except AisApiError:
            self._breaker.record_failure()
            raise

        self._breaker.record_success()
        return envelope

    def _send_with_retry(
        self,
        method: str,
        url: str,
        json_body: dict[str, Any] | None,
    ) -> httpx.Response:
        """Send the call; on 401 invalidate the token and retry once."""
        for attempt in (1, 2):
            headers = {"Authorization": f"Bearer {self._bearer_token()}"}
            if json_body is not None:
                response = self._http.request(method, url, json=json_body, headers=headers)
            else:
                response = self._http.request(method, url, headers=headers)

            if response.status_code != 401 or attempt == 2:
                return response

            # 401 on first attempt → token might have just expired across
            # the boundary. Invalidate + retry once with a fresh JWT.
            logger.debug("ais request returned 401, retrying with fresh JWT (attempt %d)", attempt)
            self._invalidate_token()

        # Unreachable — the loop body always returns or continues.
        raise AisApiError("ais request retry loop exited unexpectedly")

    # — auth machinery ───────────────────────────────────────────────────

    def _bearer_token(self) -> str:
        """Return a valid owner JWT, running the key-auth dance if needed."""
        with self._token_lock:
            if self._cached_token is not None and not _token_expired(self._cached_token):
                return self._cached_token.token
            self._cached_token = self._authenticate()
            return self._cached_token.token

    def _invalidate_token(self) -> None:
        """Drop the cached JWT — call on 401 to force a fresh handshake."""
        with self._token_lock:
            self._cached_token = None

    def _authenticate(self) -> _CachedToken:
        """Run challenge → sign → did-prove. Raises on any failure."""
        key_file = self._load_key_file()

        challenge_url = f"{self._base_url}/v1/auth/challenge"
        challenge_res = self._http.post(challenge_url, json={"userDid": self._user_did})
        challenge_body = _envelope(challenge_res, "auth/challenge")
        nonce = _require_str(challenge_body, "nonce")
        exp = _require_int(challenge_body, "exp")
        hmac_envelope = _require_str(challenge_body, "hmac")

        signature = key_auth.sign_challenge(
            private_key_b64=key_file.private_key,
            user_did=self._user_did,
            nonce=nonce,
            exp=exp,
        )

        prove_res = self._http.post(
            f"{self._base_url}/v1/auth/did-prove",
            json={
                "userDid": self._user_did,
                "nonce": nonce,
                "exp": exp,
                "hmac": hmac_envelope,
                "signature": signature,
            },
        )
        prove_body = _envelope(prove_res, "auth/did-prove")
        token = _require_str(prove_body, "bearerToken")
        expires_at = _require_str(prove_body, "expiresAt")

        logger.debug(
            "ais key-auth succeeded for %s (token expires %s)",
            self._user_did,
            expires_at,
        )
        return _CachedToken(token=token, expires_at=expires_at)

    def _load_key_file(self) -> key_auth.KeyFile:
        from pathlib import Path

        keys_dir = Path(self._keys_dir) if self._keys_dir else None
        key_file = key_auth.read_key_file(self._user_did, keys_dir=keys_dir)
        if key_file is None:
            raise FileNotFoundError(
                f"No AIS key file for {self._user_did}. Run `npx aismemory enable-key-auth` first."
            )
        return key_file


# ───────────────────────────────────────────────────────────────────────────
# Response-parsing helpers
# ───────────────────────────────────────────────────────────────────────────


def _envelope(response: httpx.Response, op: str) -> dict[str, Any]:
    """Unwrap the AIS ``{success, data, error}`` response envelope.

    Raises ``AisApiError`` with a useful message when the call failed.
    """
    try:
        body: Any = response.json()
    except ValueError as exc:
        raise AisApiError(f"ais: {op} returned non-JSON ({response.status_code})") from exc

    if not isinstance(body, dict):
        raise AisApiError(f"ais: {op} returned non-object payload")

    if not response.is_success or not body.get("success"):
        err = body.get("error") if isinstance(body.get("error"), dict) else {}
        code = err.get("code") if isinstance(err, dict) else None
        message = err.get("message") if isinstance(err, dict) else None
        raise AisApiError(
            f"ais: {op} failed ({response.status_code}): {message or code or 'unknown error'}"
        )

    data = body.get("data")
    if not isinstance(data, dict):
        raise AisApiError(f"ais: {op} succeeded but `data` missing or malformed")
    return data


def _parse_memory(raw: dict[str, Any] | None) -> Memory | None:
    """Best-effort parse of a memory row. Returns ``None`` for non-dict
    inputs so callers can dot-chain over heterogeneous lists.
    """
    if not isinstance(raw, dict):
        return None
    try:
        return Memory(
            id=str(raw["id"]),
            content=str(raw.get("content", "")),
            type=str(raw.get("type", "fact")),
            importance=float(raw.get("importance", 0.0) or 0.0),
            raw=raw,
        )
    except (KeyError, ValueError, TypeError):
        return None


def _parse_memory_list(envelope_data: dict[str, Any]) -> list[Memory]:
    """Pull ``memories`` out of the recall envelope and parse each row."""
    raw_list = envelope_data.get("memories")
    if not isinstance(raw_list, list):
        return []
    parsed = [_parse_memory(m) for m in raw_list]
    return [m for m in parsed if m is not None]


def _require_str(d: dict[str, Any], key: str) -> str:
    value = d.get(key)
    if not isinstance(value, str):
        raise AisApiError(f"Response missing or non-string field: {key!r}")
    return value


def _require_int(d: dict[str, Any], key: str) -> int:
    value = d.get(key)
    if not isinstance(value, int):
        raise AisApiError(f"Response missing or non-integer field: {key!r}")
    return value


def _token_expired(token: _CachedToken) -> bool:
    """Treat a token as expired ``JWT_REFRESH_MARGIN_SECONDS`` before its
    server-stated ``expiresAt`` so we never race the boundary.
    """
    from datetime import UTC, datetime, timedelta

    try:
        expires = datetime.fromisoformat(token.expires_at.replace("Z", "+00:00"))
    except ValueError:
        # Malformed timestamp from the server — pessimistically treat as expired.
        return True

    return datetime.now(UTC) + timedelta(seconds=JWT_REFRESH_MARGIN_SECONDS) >= expires


class AisApiError(RuntimeError):
    """Raised when an AIS HTTP call returns a non-success envelope.

    The plugin's tool-call dispatch turns this into a JSON tool-error
    response; the runtime auth path lets it propagate so callers see
    why their call failed.
    """
