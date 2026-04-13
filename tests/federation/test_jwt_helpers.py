"""Tests for nima_core.federation.jwt — 4 tests."""

from __future__ import annotations

import os
import stat
import time
from pathlib import Path

import pytest
from fastapi import HTTPException

from nima_core.federation.jwt import (
    RevocationList,
    decode_jwt_unverified,
    load_or_create_ed25519_keypair,
    sign_jwt,
    verify_jwt,
)


def test_ed25519_keypair_generation(tmp_path: Path) -> None:
    key_path = tmp_path / "hub.key"
    priv, pub = load_or_create_ed25519_keypair(key_path)

    assert len(priv) == 32
    assert len(pub) == 32
    assert key_path.exists()
    assert key_path.with_suffix(".pub").exists()

    # chmod 0600
    mode = oct(stat.S_IMODE(os.stat(str(key_path)).st_mode))
    assert mode == oct(0o600), f"Expected 0600, got {mode}"

    # Load again — must return same bytes
    priv2, pub2 = load_or_create_ed25519_keypair(key_path)
    assert priv == priv2
    assert pub == pub2


def test_jwt_sign_and_verify_roundtrip(tmp_path: Path) -> None:
    key_path = tmp_path / "hub.key"
    priv, pub = load_or_create_ed25519_keypair(key_path)

    payload = {
        "iss": "nima-hub",
        "sub": "node-1",
        "user_id": "user-a",
        "groups": ["g1", "g2"],
        "exp": int(time.time()) + 300,
        "jti": "test-jti-1",
    }
    token = sign_jwt(payload, priv)
    assert isinstance(token, str)
    assert token.count(".") == 2

    decoded = verify_jwt(token, pub)
    assert decoded["sub"] == "node-1"
    assert decoded["groups"] == ["g1", "g2"]
    assert decoded["iss"] == "nima-hub"


def test_jwt_expiry_rejects_expired_token(tmp_path: Path) -> None:
    key_path = tmp_path / "hub.key"
    priv, pub = load_or_create_ed25519_keypair(key_path)

    # Expired 60s ago
    payload = {
        "iss": "nima-hub",
        "sub": "node-expired",
        "exp": int(time.time()) - 60,
        "jti": "test-jti-expired",
    }
    token = sign_jwt(payload, priv)

    # No grace — must reject
    with pytest.raises(HTTPException) as exc_info:
        verify_jwt(token, pub, grace_seconds=0)
    assert exc_info.value.status_code == 401

    # grace_seconds=30 — still expired (60s ago, grace only 30s)
    with pytest.raises(HTTPException):
        verify_jwt(token, pub, grace_seconds=30)

    # grace_seconds=61 — within grace window, must accept
    decoded = verify_jwt(token, pub, grace_seconds=61)
    assert decoded["sub"] == "node-expired"

    # Token expired only 30s ago — grace_seconds=60 must accept
    payload2 = {
        "iss": "nima-hub",
        "sub": "node-recent-expire",
        "exp": int(time.time()) - 30,
        "jti": "test-jti-recent",
    }
    token2 = sign_jwt(payload2, priv)
    decoded2 = verify_jwt(token2, pub, grace_seconds=60)
    assert decoded2["sub"] == "node-recent-expire"


def test_revocation_list_add_and_check() -> None:
    rl = RevocationList(ttl_seconds=30 * 86400)

    assert not rl.is_revoked("node-x")

    rl.add_node("node-x")
    assert rl.is_revoked("node-x")

    # remove (admin override)
    rl.remove_node("node-x")
    assert not rl.is_revoked("node-x")

    # TTL expiry: manually backdate the entry
    rl.add_node("node-old")
    rl._entries["node-old"] = time.time() - (31 * 86400)  # 31 days ago
    assert not rl.is_revoked("node-old")  # should expire and return False
    assert "node-old" not in rl._entries  # cleaned up
