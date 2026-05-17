"""Tests for ``ais.key_auth`` — Ed25519 signing + key-file I/O.

No network. The signing round-trip uses ``cryptography``'s verifier to
prove that a signature produced by ``sign_challenge`` is valid against
the same key, which means the wire format (canonical message bytes +
base64url encoding) matches the TS reference.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from ais import key_auth


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _make_keypair_b64() -> tuple[str, str, Ed25519PrivateKey]:
    """Return (private_b64, public_b64, private_key_obj) for tests."""
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()

    from cryptography.hazmat.primitives import serialization

    raw_priv = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    raw_pub = pub.public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )
    return _b64url(raw_priv), _b64url(raw_pub), priv


def test_sign_challenge_round_trips() -> None:
    """Signing a challenge with our helper must verify against the same key."""
    priv_b64, pub_b64, priv = _make_keypair_b64()

    user_did = "did:web:ais.agentsandswarms.ai:users:test"
    nonce = "abc123"
    exp = 1234567890

    sig_b64 = key_auth.sign_challenge(
        private_key_b64=priv_b64,
        user_did=user_did,
        nonce=nonce,
        exp=exp,
    )
    sig = _b64url_decode(sig_b64)
    expected_message = f"{user_did}\n{nonce}\n{exp}".encode()

    # Verify with the public half — raises InvalidSignature if mismatched.
    priv.public_key().verify(sig, expected_message)
    # And the public key bytes round-trip through our base64url codec.
    assert _b64url_decode(pub_b64)


def test_sign_challenge_rejects_short_seed() -> None:
    with pytest.raises(ValueError, match="32-byte Ed25519 seed"):
        key_auth.sign_challenge(
            private_key_b64=_b64url(b"too short"),
            user_did="did:test",
            nonce="n",
            exp=1,
        )


def test_read_key_file_returns_none_for_missing(tmp_path: Path) -> None:
    out = key_auth.read_key_file("did:web:nope", keys_dir=tmp_path)
    assert out is None


def test_read_key_file_parses_v1(tmp_path: Path) -> None:
    user_did = "did:web:ais.agentsandswarms.ai:users:r1"
    body = {
        "version": 1,
        "userId": "r1",
        "userDid": user_did,
        "keyType": "Ed25519",
        "privateKey": _b64url(b"\x00" * 32),
        "publicKey": _b64url(b"\x00" * 32),
        "publicKeyJwk": {"kty": "OKP", "crv": "Ed25519", "x": _b64url(b"\x00" * 32)},
        "createdAt": "2026-05-15T00:00:00Z",
    }
    (tmp_path / f"{user_did}.json").write_text(json.dumps(body))

    parsed = key_auth.read_key_file(user_did, keys_dir=tmp_path)
    assert parsed is not None
    assert parsed.user_did == user_did
    assert parsed.public_key_jwk.kty == "OKP"
    assert parsed.public_key_jwk.crv == "Ed25519"


def test_read_key_file_rejects_unsupported_version(tmp_path: Path) -> None:
    user_did = "did:web:test:v2"
    body = {"version": 2, "userId": "x", "userDid": user_did}
    (tmp_path / f"{user_did}.json").write_text(json.dumps(body))

    with pytest.raises(ValueError, match="Unsupported key file version"):
        key_auth.read_key_file(user_did, keys_dir=tmp_path)


def test_discover_single_key_file_only_when_exactly_one(tmp_path: Path) -> None:
    # Empty directory → None.
    assert key_auth.discover_single_key_file(keys_dir=tmp_path) is None

    body = {
        "version": 1,
        "userId": "u1",
        "userDid": "did:web:test:u1",
        "keyType": "Ed25519",
        "privateKey": _b64url(b"\x00" * 32),
        "publicKey": _b64url(b"\x00" * 32),
        "publicKeyJwk": {"kty": "OKP", "crv": "Ed25519", "x": _b64url(b"\x00" * 32)},
        "createdAt": "2026-05-15T00:00:00Z",
    }
    (tmp_path / "did:web:test:u1.json").write_text(json.dumps(body))

    one = key_auth.discover_single_key_file(keys_dir=tmp_path)
    assert one is not None
    assert one.user_did == "did:web:test:u1"

    # Adding a second key disables auto-discovery.
    (tmp_path / "did:web:test:u2.json").write_text(
        json.dumps({**body, "userDid": "did:web:test:u2"})
    )
    assert key_auth.discover_single_key_file(keys_dir=tmp_path) is None
