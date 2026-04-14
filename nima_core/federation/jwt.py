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

# Admission tokens are persisted in the hub SQLite DB so that a separate
# admin process (e.g., the PR5 mint CLI running on the hub machine) can
# insert rows that the running hub server sees when consuming the token
# during /federation/admit. The module-level lock guards only the
# in-process serialization of DB transactions so two concurrent consume
# calls inside the same hub process can't both win a single-use token.
_ADMISSION_LOCK = threading.Lock()


def _admission_db_path(db_path: Optional[Path] = None) -> str:
    """Resolve the DB path for admission-token storage.

    Defaults to NIMA_DB_PATH from the config module. Allowing an override
    makes the functions testable against a temp DB without monkeypatching.
    """
    if db_path is not None:
        return str(db_path)
    # Import lazily so the cryptography helpers above don't force a
    # config import at module-load time.
    from nima_core.config import NIMA_DB_PATH
    return str(NIMA_DB_PATH)


def _open_admission_conn(db_path: Optional[Path] = None):
    """Open a plain sqlite3 connection and ensure the admission_tokens table.

    Deliberately does NOT use ``get_unified_conn`` — the unified path runs
    the full NIMA schema bootstrap, which collides with stripped-down test
    fixtures that only stand up the subset of tables they need. Admission
    tokens are self-contained, so a plain stdlib connection plus a local
    ``CREATE TABLE IF NOT EXISTS`` is sufficient and keeps this helper
    usable from any process (the mint CLI, the hub server, tests).
    """
    import sqlite3 as _sqlite3

    resolved = Path(_admission_db_path(db_path))
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = _sqlite3.connect(str(resolved))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS admission_tokens ("
        "token TEXT PRIMARY KEY, "
        "node_id_hint TEXT NOT NULL, "
        "expires_at INTEGER NOT NULL, "
        "consumed_at INTEGER"
        ")"
    )
    return conn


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


def generate_admission_token(
    node_id_hint: str,
    *,
    db_path: Optional[Path] = None,
    ttl_seconds: int = 3600,
) -> str:
    """Generate a single-use admission token and persist it in the hub DB.

    Called by the PR5 mint CLI on the hub machine, by the live hub
    server, or directly in tests. The token is stored in the
    ``admission_tokens`` table with ``expires_at = now + ttl_seconds``
    and ``consumed_at = NULL`` so a separate process (e.g., the running
    hub server handling /federation/admit) can read and consume it.
    """
    if ttl_seconds <= 0:
        raise ValueError(
            f"ttl_seconds must be > 0 (got {ttl_seconds}); "
            "a zero or negative TTL would persist an already-expired row."
        )

    token = str(uuid.uuid4())
    expires_at = int(time.time()) + ttl_seconds

    with _ADMISSION_LOCK:
        conn = _open_admission_conn(db_path)
        try:
            conn.execute(
                "INSERT INTO admission_tokens "
                "(token, node_id_hint, expires_at, consumed_at) "
                "VALUES (?, ?, ?, NULL)",
                (token, node_id_hint, expires_at),
            )
            conn.commit()
        finally:
            conn.close()

    return token


def consume_admission_token(
    token: str,
    *,
    db_path: Optional[Path] = None,
) -> Optional[str]:
    """Consume and validate a single-use admission token.

    Returns the stored ``node_id_hint`` on successful single-use consume,
    or ``None`` if the token is unknown, already consumed, or expired.
    The read-check-update sequence runs under an in-process lock AND a
    SQL guard on ``consumed_at IS NULL``, so concurrent consumers inside
    the same hub process can't both win.
    """
    with _ADMISSION_LOCK:
        conn = _open_admission_conn(db_path)
        try:
            now = int(time.time())
            row = conn.execute(
                "SELECT node_id_hint, expires_at, consumed_at "
                "FROM admission_tokens WHERE token = ?",
                (token,),
            ).fetchone()
            if row is None:
                return None
            node_id_hint, expires_at, consumed_at = row
            if consumed_at is not None:
                return None
            if now > int(expires_at):
                return None

            # Re-assert expiry AND single-use inside the UPDATE so a token
            # that expires between the SELECT and the UPDATE (across
            # multiple consumers blocked on the lock / DB) cannot still
            # be consumed. `consumed_at IS NULL` enforces single-use;
            # `expires_at >= ?` enforces liveness.
            cur = conn.execute(
                "UPDATE admission_tokens SET consumed_at = ? "
                "WHERE token = ? "
                "  AND consumed_at IS NULL "
                "  AND expires_at >= ?",
                (now, token, now),
            )
            conn.commit()
            if cur.rowcount != 1:
                # Lost the race with another consumer OR expired under us.
                return None
            return node_id_hint
        finally:
            conn.close()
