"""Tests for ``ais.client.AISClient`` — auth dance + 5 endpoint methods.

Uses ``pytest-httpx`` to mock the AIS REST surface. The fixtures stub
the challenge/prove handshake the first time auth is needed, then
assert that the actual recall/remember/full_context/dream calls go
out with the right Authorization header.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from pytest_httpx import HTTPXMock

from ais.breaker import CircuitBreaker
from ais.client import (
    DEFAULT_DOMAIN,
    AisApiError,
    AISClient,
)
from tests.conftest import IsolatedKeySetup

# ───────────────────────────────────────────────────────────────────────────
# Helpers — stub the auth dance so individual tests can focus on the call
# under test rather than re-stubbing challenge/prove every time.
# ───────────────────────────────────────────────────────────────────────────


def _stub_auth(httpx_mock: HTTPXMock, *, user_did: str, exp: int = 9999999999) -> str:
    base = f"https://{DEFAULT_DOMAIN}"
    httpx_mock.add_response(
        method="POST",
        url=f"{base}/v1/auth/challenge",
        json={"success": True, "data": {"nonce": "test-nonce", "exp": exp, "hmac": "test-hmac"}},
    )
    httpx_mock.add_response(
        method="POST",
        url=f"{base}/v1/auth/did-prove",
        json={
            "success": True,
            "data": {
                "bearerToken": "test-jwt",
                "expiresAt": "2099-01-01T00:00:00Z",
            },
        },
    )
    return "test-jwt"


def _make_client(keys: IsolatedKeySetup) -> AISClient:
    return AISClient(user_did=keys.user_did, keys_dir=str(keys.keys_dir))


# ───────────────────────────────────────────────────────────────────────────
# Auth dance
# ───────────────────────────────────────────────────────────────────────────


def test_first_call_runs_challenge_and_prove(
    httpx_mock: HTTPXMock, isolated_keys: IsolatedKeySetup
) -> None:
    _stub_auth(httpx_mock, user_did=isolated_keys.user_did)
    # And one recall after auth.
    httpx_mock.add_response(
        method="GET",
        url=f"https://{DEFAULT_DOMAIN}/v1/agents/a1/memory?query=hello&limit=10",
        json={"success": True, "data": {"memories": []}},
    )

    with _make_client(isolated_keys) as client:
        client.recall("a1", "hello")

    # 3 requests total: challenge + prove + recall.
    assert len(httpx_mock.get_requests()) == 3
    # Recall must carry the Bearer header.
    recall_req = httpx_mock.get_requests()[-1]
    assert recall_req.headers["Authorization"] == "Bearer test-jwt"


def test_401_triggers_one_retry_with_fresh_jwt(
    httpx_mock: HTTPXMock, isolated_keys: IsolatedKeySetup
) -> None:
    # First auth round.
    _stub_auth(httpx_mock, user_did=isolated_keys.user_did)
    # First recall returns 401.
    httpx_mock.add_response(
        method="GET",
        url=f"https://{DEFAULT_DOMAIN}/v1/agents/a1/memory?query=x&limit=10",
        status_code=401,
        json={"success": False, "error": {"code": "UNAUTHORIZED"}},
    )
    # Plugin re-auths.
    _stub_auth(httpx_mock, user_did=isolated_keys.user_did)
    # Retry succeeds.
    httpx_mock.add_response(
        method="GET",
        url=f"https://{DEFAULT_DOMAIN}/v1/agents/a1/memory?query=x&limit=10",
        json={"success": True, "data": {"memories": []}},
    )

    with _make_client(isolated_keys) as client:
        client.recall("a1", "x")


# ───────────────────────────────────────────────────────────────────────────
# recall
# ───────────────────────────────────────────────────────────────────────────


def test_recall_parses_memories(httpx_mock: HTTPXMock, isolated_keys: IsolatedKeySetup) -> None:
    _stub_auth(httpx_mock, user_did=isolated_keys.user_did)
    httpx_mock.add_response(
        method="GET",
        url=f"https://{DEFAULT_DOMAIN}/v1/agents/a1/memory?query=color&limit=10",
        json={
            "success": True,
            "data": {
                "memories": [
                    {"id": "m1", "content": "user favors teal", "type": "fact", "importance": 0.9},
                    {
                        "id": "m2",
                        "content": "team standup Mondays",
                        "type": "context",
                        "importance": 0.4,
                    },
                ]
            },
        },
    )

    with _make_client(isolated_keys) as client:
        out = client.recall("a1", "color")

    assert [m.id for m in out] == ["m1", "m2"]
    assert out[0].content == "user favors teal"
    assert out[0].importance == 0.9


def test_recall_returns_empty_when_breaker_open(
    isolated_keys: IsolatedKeySetup, httpx_mock: HTTPXMock
) -> None:
    breaker = CircuitBreaker(threshold=1, cooldown_seconds=60.0)
    breaker.record_failure()  # trip it
    assert breaker.is_open()

    client = AISClient(
        user_did=isolated_keys.user_did,
        keys_dir=str(isolated_keys.keys_dir),
        breaker=breaker,
    )
    try:
        # No HTTP stubs — if the breaker leaks, the test fails because
        # httpx will refuse the unmocked request.
        out = client.recall("a1", "anything")
        assert out == []
    finally:
        client.close()


def test_recall_records_breaker_failure_on_5xx(
    httpx_mock: HTTPXMock, isolated_keys: IsolatedKeySetup
) -> None:
    _stub_auth(httpx_mock, user_did=isolated_keys.user_did)
    httpx_mock.add_response(
        method="GET",
        url=f"https://{DEFAULT_DOMAIN}/v1/agents/a1/memory?query=x&limit=10",
        status_code=500,
        json={"success": False, "error": {"code": "INTERNAL_ERROR"}},
    )

    breaker = CircuitBreaker(threshold=3)
    client = AISClient(
        user_did=isolated_keys.user_did,
        keys_dir=str(isolated_keys.keys_dir),
        breaker=breaker,
    )
    try:
        with pytest.raises(AisApiError):
            client.recall("a1", "x")
    finally:
        client.close()
    assert breaker.consecutive_failures == 1


# ───────────────────────────────────────────────────────────────────────────
# remember
# ───────────────────────────────────────────────────────────────────────────


def test_remember_posts_payload(httpx_mock: HTTPXMock, isolated_keys: IsolatedKeySetup) -> None:
    _stub_auth(httpx_mock, user_did=isolated_keys.user_did)
    httpx_mock.add_response(
        method="POST",
        url=f"https://{DEFAULT_DOMAIN}/v1/agents/a1/memory",
        json={
            "success": True,
            "data": {
                "id": "m99",
                "agentId": "a1",
                "content": "user likes Python",
                "type": "fact",
                "tier": "active",
                "importance": 0.8,
            },
        },
    )

    with _make_client(isolated_keys) as client:
        memory = client.remember(
            "a1",
            content="user likes Python",
            memory_type="fact",
            importance=0.8,
            metadata={"profile": "coder"},
        )

    assert memory is not None
    assert memory.id == "m99"
    assert memory.content == "user likes Python"

    posted = httpx_mock.get_requests()[-1]
    assert posted.headers["Authorization"] == "Bearer test-jwt"
    body: dict[str, Any] = httpx_decode_json(posted)
    assert body["content"] == "user likes Python"
    assert body["type"] == "fact"
    assert body["importance"] == 0.8
    assert body["metadata"] == {"profile": "coder"}


# ───────────────────────────────────────────────────────────────────────────
# full_context
# ───────────────────────────────────────────────────────────────────────────


def test_full_context_parses(httpx_mock: HTTPXMock, isolated_keys: IsolatedKeySetup) -> None:
    _stub_auth(httpx_mock, user_did=isolated_keys.user_did)
    httpx_mock.add_response(
        method="GET",
        url=f"https://{DEFAULT_DOMAIN}/v1/agents/a1/full-context",
        json={
            "success": True,
            "data": {
                "agentId": "a1",
                "identity": {"id": "a1", "name": "hermes:coder"},
                "personality": None,
                "recentMemories": [
                    {"id": "m1", "content": "hi", "type": "fact", "importance": 0.5}
                ],
            },
        },
    )

    with _make_client(isolated_keys) as client:
        ctx = client.full_context("a1")

    assert ctx is not None
    assert ctx.agent_id == "a1"
    assert ctx.agent_name == "hermes:coder"
    assert len(ctx.memories) == 1


# ───────────────────────────────────────────────────────────────────────────
# dream
# ───────────────────────────────────────────────────────────────────────────


def test_dream_posts_empty_body(httpx_mock: HTTPXMock, isolated_keys: IsolatedKeySetup) -> None:
    _stub_auth(httpx_mock, user_did=isolated_keys.user_did)
    httpx_mock.add_response(
        method="POST",
        url=f"https://{DEFAULT_DOMAIN}/v1/agents/a1/dream",
        json={"success": True, "data": {"runId": "r1", "synthesized": 4}},
    )

    with _make_client(isolated_keys) as client:
        result = client.dream("a1")

    assert result is not None
    assert result.success is True
    assert result.raw.get("runId") == "r1"


# ───────────────────────────────────────────────────────────────────────────
# resolve_or_create_agent
# ───────────────────────────────────────────────────────────────────────────


def test_resolve_existing_agent(httpx_mock: HTTPXMock, isolated_keys: IsolatedKeySetup) -> None:
    _stub_auth(httpx_mock, user_did=isolated_keys.user_did)
    httpx_mock.add_response(
        method="GET",
        url=f"https://{DEFAULT_DOMAIN}/v1/agents?ownerId={isolated_keys.user_did}&limit=100",
        json={
            "success": True,
            "data": {
                "agents": [
                    {"id": "uuid-1", "name": "hermes:coder"},
                    {"id": "uuid-2", "name": "hermes:writer"},
                ],
                "pagination": {"total": 2},
            },
        },
    )

    with _make_client(isolated_keys) as client:
        agent_id = client.resolve_or_create_agent(name="hermes:coder")

    assert agent_id == "uuid-1"
    # Only one GET — no POST because the agent already exists.
    methods = [r.method for r in httpx_mock.get_requests()]
    assert methods.count("POST") == 2  # challenge + did-prove only


def test_create_when_missing(httpx_mock: HTTPXMock, isolated_keys: IsolatedKeySetup) -> None:
    _stub_auth(httpx_mock, user_did=isolated_keys.user_did)
    httpx_mock.add_response(
        method="GET",
        url=f"https://{DEFAULT_DOMAIN}/v1/agents?ownerId={isolated_keys.user_did}&limit=100",
        json={"success": True, "data": {"agents": [], "pagination": {"total": 0}}},
    )
    httpx_mock.add_response(
        method="POST",
        url=f"https://{DEFAULT_DOMAIN}/v1/agents",
        status_code=201,
        json={
            "success": True,
            "data": {
                "id": "uuid-new",
                "name": "hermes:newbie",
                "did": "did:web:ais.agentsandswarms.ai:agents:uuid-new",
            },
        },
    )

    with _make_client(isolated_keys) as client:
        agent_id = client.resolve_or_create_agent(
            name="hermes:newbie", metadata={"managedBy": "hermes-memory-plugin"}
        )

    assert agent_id == "uuid-new"


# ───────────────────────────────────────────────────────────────────────────
# helpers used by the tests above
# ───────────────────────────────────────────────────────────────────────────


def httpx_decode_json(request: httpx.Request) -> dict[str, Any]:
    """``httpx.Request.content`` is raw bytes; parse JSON for assertions."""
    import json

    body: Any = json.loads(request.content.decode("utf-8"))
    if not isinstance(body, dict):
        raise AssertionError(f"expected JSON object, got {type(body).__name__}")
    return body
