"""DID-based key authentication for the AIS Hermes memory plugin.

Python port of ``packages/agentmemory/src/key-auth.ts`` (the canonical npm
client reference). One key per device, used across the npm aismemory MCP,
the AIS REST API, and this PyPI plugin — see the upstream design doc
``docs/plans/aismemory-hermes-plugin.md`` for the rationale and threat
model.

The protocol:

1. ``POST /v1/auth/challenge`` with ``{userDid}`` → returns
   ``{nonce, exp, hmac}``. The hmac is a server-side stateless envelope
   over the same triple; we echo it back unchanged on the prove call.
2. Sign the canonical bytes ``<userDid>\\n<nonce>\\n<exp>`` (UTF-8) with
   the user's Ed25519 private key.
3. ``POST /v1/auth/did-prove`` with ``{userDid, nonce, exp, hmac,
   signature}`` → returns ``{bearerToken, expiresAt}``. That bearer is an
   AIS owner JWT valid for ~7 days. The plugin caches it in memory and
   re-runs challenge/prove silently on 401.

This module is network-agnostic — it composes with whatever HTTP client
the plugin uses (see ``ais/client.py``). The two functions exposed are
``read_key_file`` (locate the user's key on disk) and ``sign_challenge``
(produce the base64url Ed25519 signature). The actual HTTP dance lives
in ``client.py`` so the auth path can share the plugin's circuit
breaker and retry policy.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

KEY_FILE_VERSION: Final[int] = 1
"""Schema version of the on-disk key file. Bump for breaking changes."""


# ───────────────────────────────────────────────────────────────────────────
# Types
# ───────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Ed25519PublicJwk:
    """Public key in JWK form. Mirrors the TS interface of the same name."""

    kty: str  # always "OKP"
    crv: str  # always "Ed25519"
    x: str  # base64url(raw 32-byte public key)


@dataclass(frozen=True, slots=True)
class KeyFile:
    """The on-disk shape persisted at ``~/.aismemory/keys/<userDid>.json``.

    Mirrors ``KeyFile`` in ``packages/agentmemory/src/key-auth.ts`` so the
    npm and PyPI clients can share key material on the same device.
    """

    version: int
    user_id: str
    user_did: str
    key_type: str  # "Ed25519"
    private_key: str  # base64url(raw 32-byte private key seed)
    public_key: str  # base64url(raw 32-byte public key)
    public_key_jwk: Ed25519PublicJwk
    created_at: str

    @classmethod
    def from_json(cls, raw: dict[str, object]) -> KeyFile:
        version = raw.get("version")
        if version != KEY_FILE_VERSION:
            raise ValueError(
                f"Unsupported key file version: {version!r}. "
                "Run `npx aismemory enable-key-auth` to re-enroll."
            )
        jwk = raw.get("publicKeyJwk")
        if not isinstance(jwk, dict):
            raise ValueError("publicKeyJwk missing or malformed")
        return cls(
            version=KEY_FILE_VERSION,
            user_id=_require_str(raw, "userId"),
            user_did=_require_str(raw, "userDid"),
            key_type=_require_str(raw, "keyType"),
            private_key=_require_str(raw, "privateKey"),
            public_key=_require_str(raw, "publicKey"),
            public_key_jwk=Ed25519PublicJwk(
                kty=_require_str(jwk, "kty"),
                crv=_require_str(jwk, "crv"),
                x=_require_str(jwk, "x"),
            ),
            created_at=_require_str(raw, "createdAt"),
        )


# ───────────────────────────────────────────────────────────────────────────
# Filesystem helpers
# ───────────────────────────────────────────────────────────────────────────


def default_keys_dir() -> Path:
    """Return ``~/.aismemory/keys``. Same path the npm client writes to."""
    return Path.home() / ".aismemory" / "keys"


def _key_file_path(user_did: str, keys_dir: Path | None = None) -> Path:
    return (keys_dir or default_keys_dir()) / f"{user_did}.json"


def read_key_file(user_did: str, keys_dir: Path | None = None) -> KeyFile | None:
    """Load the key for ``user_did``. Returns ``None`` if absent; raises on
    malformed JSON or unsupported schema version.
    """
    path = _key_file_path(user_did, keys_dir)
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Malformed key file at {path}: expected JSON object")
    return KeyFile.from_json(raw)


def discover_single_key_file(keys_dir: Path | None = None) -> KeyFile | None:
    """When the caller doesn't know which userDid to load, find the one key
    on disk. Returns ``None`` if zero or multiple keys are present.

    Mirrors ``discoverSingleKeyFile`` in the TS reference.
    """
    directory = keys_dir or default_keys_dir()
    if not directory.exists() or not directory.is_dir():
        return None
    candidates = sorted(p for p in directory.iterdir() if p.suffix == ".json")
    if len(candidates) != 1:
        return None
    raw = json.loads(candidates[0].read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or raw.get("version") != KEY_FILE_VERSION:
        return None
    return KeyFile.from_json(raw)


# ───────────────────────────────────────────────────────────────────────────
# Crypto: sign the canonical challenge bytes
# ───────────────────────────────────────────────────────────────────────────


def sign_challenge(*, private_key_b64: str, user_did: str, nonce: str, exp: int) -> str:
    """Sign the canonical challenge bytes with the user's Ed25519 private key.

    The canonical message is the UTF-8 encoding of
    ``f"{user_did}\\n{nonce}\\n{exp}"``. This MUST match the server's
    verification path in ``packages/agent-identity-service/src/api/routes/did-auth.ts``.

    Returns the signature as a base64url string (no padding) ready to send
    on the ``/v1/auth/did-prove`` request.
    """
    raw_seed = _b64url_decode(private_key_b64)
    if len(raw_seed) != 32:
        raise ValueError(
            f"Expected 32-byte Ed25519 seed; got {len(raw_seed)} bytes. "
            "Key file may be corrupt — re-enroll with `npx aismemory enable-key-auth`."
        )
    private_key = Ed25519PrivateKey.from_private_bytes(raw_seed)
    message = f"{user_did}\n{nonce}\n{exp}".encode()
    signature = private_key.sign(message)
    return _b64url_encode(signature)


# ───────────────────────────────────────────────────────────────────────────
# base64url helpers (no `=` padding on the wire)
# ───────────────────────────────────────────────────────────────────────────


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _require_str(d: dict[str, object], key: str) -> str:
    value = d.get(key)
    if not isinstance(value, str):
        raise ValueError(f"Missing or non-string field: {key!r}")
    return value


def _ensure_keys_dir_secure(directory: Path) -> None:
    """POSIX: ensure the keys directory is mode 0700. No-op on Windows.

    Defensive; mirrors the npm client's mkdir mode behavior. Called by
    helpers that write key material (not used in Phase 1 since enrollment
    happens via the npm CLI, but kept here for future symmetry).
    """
    if os.name == "nt":
        return
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
