"""NIMA Federation hub endpoints — FastAPI router at /federation/*.

Hub-side only. Mounted by nima_core.api.server when NIMA_FEDERATION_ROLE=="hub".
All endpoints (except /admit) require a valid Ed25519-signed JWT.
Identity is always derived from the verified JWT — body fields never override claims.
"""

from __future__ import annotations

import base64
import logging
import os
import time
import uuid
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel

from nima_core.federation.jwt import (
    RevocationList,
    consume_admission_token,
    load_or_create_ed25519_keypair,
    sign_jwt,
    verify_jwt,
)
from nima_core.storage.unified_db import get_unified_conn
from nima_core.config import NIMA_HOME, NIMA_DB_PATH

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/federation")

# Hub keypair — loaded once at import time
_KEY_PATH = Path(
    os.environ.get("NIMA_FEDERATION_KEY_PATH", str(NIMA_HOME / "federation" / "hub.key"))
)
_HUB_PRIV_BYTES, _HUB_PUB_BYTES = load_or_create_ed25519_keypair(_KEY_PATH)

# Singleton revocation list shared across all requests
_revocation_list = RevocationList()

_ADMIN_NODE_ID = os.environ.get("NIMA_FEDERATION_ADMIN_NODE_ID", "nima-hub-admin")


def _load_revocations_from_db() -> None:
    """Populate in-memory revocation list from persisted DB state on startup."""
    try:
        conn = get_unified_conn(str(NIMA_DB_PATH))
        try:
            rows = conn.execute(
                "SELECT node_id FROM admission_keys WHERE status='revoked'"
            ).fetchall()
        finally:
            conn.close()
        for (node_id,) in rows:
            _revocation_list.add_node(node_id)
    except Exception as exc:
        logger.warning("[hub_endpoints] could not load revocations from DB: %s", exc)


# Load persisted revocations so they survive hub restarts
_load_revocations_from_db()


# ── JWT dependency ─────────────────────────────────────────────────────────────

def verify_federation_jwt(authorization: str = Header(...)) -> dict:
    """Verify Bearer JWT and return decoded claims. Raises 401/403 on failure."""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization[len("Bearer "):]
    claims = verify_jwt(token, _HUB_PUB_BYTES, grace_seconds=0)
    node_id = claims.get("sub", "")
    if _revocation_list.is_revoked(node_id):
        raise HTTPException(status_code=403, detail="Node revoked")
    return claims


# ── Request / response models ──────────────────────────────────────────────────

class AdmitRequest(BaseModel):
    node_id: str
    ed25519_public_key: str
    admission_token: str


class AdmitResponse(BaseModel):
    jwt: str
    node_id: str
    hub_public_key: str


class TokenRefreshResponse(BaseModel):
    jwt: str
    exp: int


class IngestRequest(BaseModel):
    memory_id_local: int
    user_id: str
    namespace: str
    text: str
    embedding_b64: str = ""
    created_at: Optional[int] = None


class IngestResponse(BaseModel):
    hub_memory_id: int


class RetrieveRequest(BaseModel):
    query: str
    top_k: int = 10


class RetrieveResult(BaseModel):
    id: int
    text: str
    score: float
    origin_node: Optional[str] = None


class RetrieveResponse(BaseModel):
    results: List[RetrieveResult]
    federation_status: str = "hub"


class ForgetRequest(BaseModel):
    hub_memory_id: int


class ForgetResponse(BaseModel):
    status: str


class RevokeRequest(BaseModel):
    node_id: str


class RevokeResponse(BaseModel):
    status: str


class GroupsResponse(BaseModel):
    groups: List[str]


# ── Endpoints ──────────────────────────────────────────────────────────────────

@router.post("/admit", response_model=AdmitResponse)
def admit(req: AdmitRequest) -> AdmitResponse:
    """Admit a new leaf node. Verifies single-use admission token."""
    node_id_hint = consume_admission_token(req.admission_token)
    if node_id_hint is None:
        raise HTTPException(status_code=403, detail="Invalid or expired admission token")

    if req.node_id != node_id_hint:
        raise HTTPException(status_code=403, detail="Node ID mismatch")

    conn = get_unified_conn(str(NIMA_DB_PATH))
    now_ms = int(time.time() * 1000)
    try:
        conn.execute(
            "INSERT INTO admission_keys (node_id, ed25519_public_key, status, admitted_at) "
            "VALUES (?, ?, 'active', ?) "
            "ON CONFLICT(node_id) DO UPDATE SET "
            "ed25519_public_key=excluded.ed25519_public_key, "
            "status='active', admitted_at=excluded.admitted_at",
            (req.node_id, req.ed25519_public_key, now_ms),
        )
        conn.commit()
    finally:
        conn.close()

    payload = {
        "iss": "nima-hub",
        "sub": req.node_id,
        "user_id": req.node_id,
        "groups": [],
        "exp": int(time.time()) + 300,
        "jti": str(uuid.uuid4()),
    }
    token = sign_jwt(payload, _HUB_PRIV_BYTES)
    hub_pub_b64 = base64.b64encode(_HUB_PUB_BYTES).decode()
    return AdmitResponse(jwt=token, node_id=req.node_id, hub_public_key=hub_pub_b64)


@router.post("/token/refresh", response_model=TokenRefreshResponse)
def token_refresh(authorization: str = Header(...)) -> TokenRefreshResponse:
    """Refresh a JWT with a 60-second grace window for clock skew / refresh overlap."""
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization[len("Bearer "):]
    claims = verify_jwt(token, _HUB_PUB_BYTES, grace_seconds=60)
    node_id = claims.get("sub", "")
    if _revocation_list.is_revoked(node_id):
        raise HTTPException(status_code=403, detail="Node revoked")

    exp = int(time.time()) + 300
    new_payload = {
        "iss": "nima-hub",
        "sub": node_id,
        "user_id": claims.get("user_id", node_id),
        "groups": claims.get("groups", []),
        "exp": exp,
        "jti": str(uuid.uuid4()),
    }
    new_token = sign_jwt(new_payload, _HUB_PRIV_BYTES)
    return TokenRefreshResponse(jwt=new_token, exp=exp)


@router.post("/ingest", response_model=IngestResponse)
def ingest(
    req: IngestRequest, claims: dict = Depends(verify_federation_jwt)
) -> IngestResponse:
    """Ingest a memory from a leaf node. origin_node always from JWT, never body."""
    origin_node = claims["sub"]

    # Authorize req.namespace against JWT claims so a leaf cannot write into
    # another tenant's namespace just by choosing a string. Only the user's
    # own namespace (user_id or origin_node) and explicitly-granted groups
    # are accepted.
    allowed_namespaces = {claims.get("user_id") or origin_node}
    allowed_namespaces.update(ns for ns in claims.get("groups", []) if ns)
    if req.namespace not in allowed_namespaces:
        raise HTTPException(status_code=403, detail="Namespace not permitted")

    embedding: Optional[bytes] = None
    if req.embedding_b64:
        try:
            embedding = base64.b64decode(req.embedding_b64)
        except Exception:
            embedding = None

    conn = get_unified_conn(str(NIMA_DB_PATH))
    try:
        cur = conn.execute(
            "INSERT OR IGNORE INTO memory_nodes "
            "(namespace, text, embedding, created_at, origin_node, "
            "origin_local_id, federation_sync_status) "
            "VALUES (?, ?, ?, ?, ?, ?, 'synced')",
            (
                req.namespace,
                req.text,
                embedding,
                req.created_at or int(time.time()),
                origin_node,
                req.memory_id_local,
            ),
        )
        conn.commit()
        if cur.lastrowid and cur.rowcount > 0:
            hub_memory_id = cur.lastrowid
        else:
            # Row already exists (duplicate delivery) — return the existing hub id
            row = conn.execute(
                "SELECT id FROM memory_nodes WHERE origin_node=? AND origin_local_id=?",
                (origin_node, req.memory_id_local),
            ).fetchone()
            hub_memory_id = row[0] if row else cur.lastrowid
    finally:
        conn.close()

    return IngestResponse(hub_memory_id=hub_memory_id)


@router.post("/retrieve", response_model=RetrieveResponse)
def retrieve(
    req: RetrieveRequest, claims: dict = Depends(verify_federation_jwt)
) -> RetrieveResponse:
    """Retrieve memories. Namespace filter from JWT claims.groups — body cannot override.

    # PR6: wire in full RRFRetriever with federation-aware signals
    """
    allowed_groups: list = claims.get("groups", [])
    user_id = claims.get("user_id", claims.get("sub", ""))
    namespaces = list({user_id} | set(allowed_groups))

    if not namespaces:
        return RetrieveResponse(results=[], federation_status="hub")

    conn = get_unified_conn(str(NIMA_DB_PATH))
    try:
        placeholders = ",".join("?" * len(namespaces))
        rows = conn.execute(
            f"SELECT id, text, origin_node FROM memory_nodes "  # noqa: S608
            f"WHERE namespace IN ({placeholders}) AND is_ghost=0 "
            f"LIMIT ?",
            (*namespaces, req.top_k),
        ).fetchall()
    finally:
        conn.close()

    results = [
        RetrieveResult(id=r[0], text=r[1], score=1.0, origin_node=r[2])
        for r in rows
    ]
    return RetrieveResponse(results=results, federation_status="hub")


@router.post("/forget", response_model=ForgetResponse)
def forget(
    req: ForgetRequest, claims: dict = Depends(verify_federation_jwt)
) -> ForgetResponse:
    """Delete a hub memory. Only the origin node may delete its own rows."""
    origin_node = claims["sub"]
    conn = get_unified_conn(str(NIMA_DB_PATH))
    try:
        cur = conn.execute(
            "DELETE FROM memory_nodes WHERE id=? AND origin_node=?",
            (req.hub_memory_id, origin_node),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(
                status_code=404, detail="Memory not found or not owned by this node"
            )
    finally:
        conn.close()

    return ForgetResponse(status="deleted")


@router.post("/revoke", response_model=RevokeResponse)
def revoke(
    req: RevokeRequest, claims: dict = Depends(verify_federation_jwt)
) -> RevokeResponse:
    """Revoke a leaf node. Admin-only."""
    caller = claims.get("sub", "")
    if caller != "nima-hub-admin" and caller != _ADMIN_NODE_ID:
        raise HTTPException(status_code=403, detail="Admin access required")

    conn = get_unified_conn(str(NIMA_DB_PATH))
    now_ms = int(time.time() * 1000)
    try:
        conn.execute(
            "UPDATE admission_keys SET status='revoked', revoked_at=? WHERE node_id=?",
            (now_ms, req.node_id),
        )
        conn.commit()
    finally:
        conn.close()

    _revocation_list.add_node(req.node_id)
    return RevokeResponse(status="revoked")


@router.get("/groups", response_model=GroupsResponse)
def groups(claims: dict = Depends(verify_federation_jwt)) -> GroupsResponse:
    """Return group namespaces for the calling node's user_id."""
    user_id = claims.get("user_id", claims.get("sub", ""))
    conn = get_unified_conn(str(NIMA_DB_PATH))
    try:
        rows = conn.execute(
            "SELECT group_namespace FROM user_groups WHERE user_id=?",
            (user_id,),
        ).fetchall()
    except Exception:
        rows = []
    finally:
        conn.close()

    return GroupsResponse(groups=[r[0] for r in rows])
