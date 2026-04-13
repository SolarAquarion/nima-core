"""Ed25519 JWT helpers for NIMA federation.

Hand-rolled JWS compact serialization using the `cryptography` library.
No new dependencies — `cryptography` ships with sqlean's build environment
and is available in the Python stdlib on macOS 10.15+.
"""

from __future__ import annotations

import base64
import json
import os
import stat
import threading
import time
import uuid
from pathlib import Path
from typing import Dict, Optional, Tuple

from fastapi import HTTPException

from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

import logging

logger = logging.getLogger(__name__)

# In-memory store for single-use admission tokens: token -> (expires_at, node_id_hint)
_ADMISSION_TOKENS: Dict[str, Tuple[float, str]] = {}
_ADMISSION_LOCK = threading.Lock()


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    # Restore padding
    pad = 4 - len(s) % 4
    if pad != 4:
        s += "=" * pad
    return base64.urlsafe_b64decode(s)


def load_or_create_ed25519_keypair(key_path: Path) -> Tuple[bytes, bytes]:
    """Load Ed25519 (private_bytes, public_bytes) from disk or create if missing.

    Private key stored at path with chmod 0600. Returns raw Ed25519 key bytes
    (32 bytes each in raw format).
    """
    pub_path = key_path.with_suffix(".pub")

    if key_path.exists() and pub_path.exists():
        priv_raw = key_path.read_bytes()
        pub_raw = pub_path.read_bytes()
        return priv_raw, pub_raw

    key_path.parent.mkdir(parents=True, exist_ok=True)
    private_key = Ed25519PrivateKey.generate()
    public_key = private_key.public_key()

    priv_raw = private_key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    pub_raw = public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)

    key_path.write_bytes(priv_raw)
    os.chmod(str(key_path), stat.S_IRUSR | stat.S_IWUSR)  # 0600
    pub_path.write_bytes(pub_raw)

    return priv_raw, pub_raw


def sign_jwt(payload: dict, private_key_bytes: bytes) -> str:
    """Sign a JWT payload with Ed25519 private key. Returns JWS compact serialization."""
    header = {"alg": "EdDSA", "typ": "JWT"}
    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode())
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{header_b64}.{payload_b64}".encode()

    private_key = Ed25519PrivateKey.from_private_bytes(private_key_bytes)
    signature = private_key.sign(signing_input)
    sig_b64 = _b64url_encode(signature)

    return f"{header_b64}.{payload_b64}.{sig_b64}"


def verify_jwt(token: str, public_key_bytes: bytes, grace_seconds: int = 0) -> dict:
    """Verify and decode JWT. Raise HTTPException(401) on invalid signature or expired.

    grace_seconds: accept tokens up to this many seconds past exp.
    Pass 60 from the /token/refresh endpoint to handle clock skew.
    """
    try:
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("malformed token")
        header_b64, payload_b64, sig_b64 = parts
        signing_input = f"{header_b64}.{payload_b64}".encode()
        signature = _b64url_decode(sig_b64)

        public_key = Ed25519PublicKey.from_public_bytes(public_key_bytes)
        public_key.verify(signature, signing_input)  # raises if invalid

        payload = json.loads(_b64url_decode(payload_b64))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=401, detail=f"Invalid token: {exc}") from exc

    exp = payload.get("exp", 0)
    now = time.time()
    if now > exp + grace_seconds:
        raise HTTPException(status_code=401, detail="Token expired")

    return payload


def decode_jwt_unverified(token: str) -> dict:
    """Decode JWT without verification (for TTL checks before refresh attempt)."""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return {}
        return json.loads(_b64url_decode(parts[1]))
    except Exception:
        return {}


class RevocationList:
    """Thread-safe in-memory revocation list.

    node_ids stay in the list for 30 days to prevent accidental re-admission.
    """

    def __init__(self, ttl_seconds: int = 30 * 86400) -> None:
        self._ttl = ttl_seconds
        self._entries: Dict[str, float] = {}  # node_id -> revoked_at
        self._lock = threading.Lock()

    def add_node(self, node_id: str) -> None:
        with self._lock:
            self._entries[node_id] = time.time()

    def is_revoked(self, node_id: str) -> bool:
        with self._lock:
            revoked_at = self._entries.get(node_id)
            if revoked_at is None:
                return False
            if time.time() - revoked_at > self._ttl:
                del self._entries[node_id]
                return False
            return True

    def remove_node(self, node_id: str) -> None:
        """Admin override: remove a node from the revocation list."""
        with self._lock:
            self._entries.pop(node_id, None)


def generate_admission_token(node_id_hint: str) -> str:
    """Generate a single-use admission token with 1-hour TTL.

    Called by the provisioning script (PR5) or directly in tests.
    """
    token = str(uuid.uuid4())
    expires_at = time.time() + 3600
    with _ADMISSION_LOCK:
        _ADMISSION_TOKENS[token] = (expires_at, node_id_hint)
    return token


def consume_admission_token(token: str) -> Optional[str]:
    """Consume and validate an admission token. Returns node_id_hint or None if invalid."""
    with _ADMISSION_LOCK:
        entry = _ADMISSION_TOKENS.pop(token, None)
    if entry is None:
        return None
    expires_at, node_id_hint = entry
    if time.time() > expires_at:
        return None
    return node_id_hint
