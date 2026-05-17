"""Shared fixtures.

The ``isolated_keys`` fixture seeds a freshly-generated Ed25519 keypair
into a tmp_path-scoped keys directory and returns the path plus the
canonical userDid. Tests that exercise the full client path use this
so ``_load_key_file`` returns a real key without touching ``~/.aismemory``.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


@dataclass(frozen=True, slots=True)
class IsolatedKeySetup:
    user_did: str
    keys_dir: Path
    private_key: Ed25519PrivateKey


@pytest.fixture
def isolated_keys(tmp_path: Path) -> Iterator[IsolatedKeySetup]:
    """A freshly-generated Ed25519 keypair on disk, isolated from $HOME."""
    user_did = "did:web:ais.agentsandswarms.ai:users:test-user"
    keys_dir = tmp_path / "keys"
    keys_dir.mkdir(parents=True)

    priv = Ed25519PrivateKey.generate()
    raw_priv = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    raw_pub = priv.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    priv_b64 = _b64url(raw_priv)
    pub_b64 = _b64url(raw_pub)

    body = {
        "version": 1,
        "userId": "test-user",
        "userDid": user_did,
        "keyType": "Ed25519",
        "privateKey": priv_b64,
        "publicKey": pub_b64,
        "publicKeyJwk": {"kty": "OKP", "crv": "Ed25519", "x": pub_b64},
        "createdAt": "2026-05-17T00:00:00Z",
    }
    (keys_dir / f"{user_did}.json").write_text(json.dumps(body))

    yield IsolatedKeySetup(user_did=user_did, keys_dir=keys_dir, private_key=priv)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")
