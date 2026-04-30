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
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Union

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
from nima_core.config import (
    NIMA_HOME,
    NIMA_DB_PATH,
    NIMA_FEDERATION_JWT_TTL_SECS,
    NIMA_FEDERATION_KEY_PATH,
    NIMA_FEDERATION_ADMIN_NODE_ID,
)
from nima_core.federation import hub_rrf, pg_graph, pg_storage

logger = logging.getLogger(__name__)


def _build_retriever():
    from nima_core.cognition.rrf_retriever import RRFRetriever
    return RRFRetriever(graph_db=NIMA_DB_PATH, fts_db=NIMA_DB_PATH)


_retriever_factory = _build_retriever

router = APIRouter(prefix="/federation")

# Hub keypair — loaded once at import time
_KEY_PATH = Path(NIMA_FEDERATION_KEY_PATH)
_HUB_PRIV_BYTES, _HUB_PUB_BYTES = load_or_create_ed25519_keypair(_KEY_PATH)

# Singleton revocation list shared across all requests
_revocation_list = RevocationList()

_ADMIN_NODE_ID = NIMA_FEDERATION_ADMIN_NODE_ID


def _load_revocations_from_db() -> None:
    """Populate in-memory revocation list from PG first, SQLite fallback."""
    try:
        rows = pg_storage.load_admission_keys_pg()
        for (node_id, status) in rows:
            if status == 'revoked':
                _revocation_list.add_node(node_id)
    except Exception as exc:
        logger.warning("[hub_endpoints] could not load revocations from PG: %s", exc)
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
        except Exception as exc2:
            logger.warning("[hub_endpoints] could not load revocations from SQLite: %s", exc2)


# Load persisted revocations so they survive hub restarts
_load_revocations_from_db()


# ── JWT dependency ─────────────────────────────────────────────────────────────

def verify_federation_jwt(authorization: str = Header(...)) -> dict:
    """Verify Bearer JWT and return decoded claims. Raises 401/403 on failure.

    Every 401/403 path bumps ``federation_auth_failures_total{reason}``
    via the metrics module so the operator can see auth pressure in
    the scrape endpoint (RFC §Phase 4 observability signal).
    """
    from nima_core.federation.metrics import record_auth_failure

    if not authorization.startswith("Bearer "):
        record_auth_failure("missing_header")
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization[len("Bearer "):]
    try:
        claims = verify_jwt(token, _HUB_PUB_BYTES, grace_seconds=0)
    except HTTPException as exc:
        # verify_jwt raises HTTPException(401, "Token expired") for TTL
        # violations and HTTPException(401, "Invalid token: ...") for
        # signature / malformed-JWT failures. Map to a bounded label
        # set so the counter keys stay small.
        detail = str(getattr(exc, "detail", ""))
        reason = "expired" if "expired" in detail.lower() else "invalid"
        record_auth_failure(reason)
        raise
    node_id = claims.get("sub", "")
    if _revocation_list.is_revoked(node_id):
        record_auth_failure("revoked")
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
    created_at: Optional[Union[int, str]] = None
    # Carry the canonical author + memory layer through to the hub so
    # /federation/pull can return them to other leaves. Optional for
    # backward-compat with leaves running older client code that
    # doesn't yet send these fields.
    who: Optional[str] = None
    layer: Optional[str] = None


class IngestResponse(BaseModel):
    hub_memory_id: int


class RetrieveRequest(BaseModel):
    query: str
    top_k: int = 10
    query_vec: Optional[List[float]] = None  # leaf-computed; skips hub Ollama call


class RetrieveResult(BaseModel):
    id: int
    text: str
    score: float
    origin_node: Optional[str] = None
    # Populated by nima_core.federation.dedup.collapse_near_duplicates:
    # duplicate_count = 1 + number of merged near-dup rows; when > 1,
    # duplicate_origins lists origin_node values of the merged rows
    # (the winner's own origin is NOT included).
    duplicate_count: int = 1
    duplicate_origins: List[str] = []


class RetrieveResponse(BaseModel):
    results: List[RetrieveResult]
    federation_status: str = "hub"


class PullRequest(BaseModel):
    cursor: int = 0
    limit: int = 100


class PullMemory(BaseModel):
    hub_memory_id: int
    namespace: str
    text: str
    origin_node: Optional[str] = None
    created_at: Optional[int] = None
    # `who` (canonical author of the turn — see WHO_ATTRIBUTION docs) and
    # `layer` (input/output/contemplation/...) used to be silently dropped
    # at pull time, leaving every federated row on every leaf with empty
    # `who`. Both are now part of the wire shape so cross-bot author
    # attribution survives the round-trip.
    who: Optional[str] = None
    layer: Optional[str] = None


class PullResponse(BaseModel):
    memories: List[PullMemory]
    next_cursor: int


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


class NarrativeRequest(BaseModel):
    window_days: int = 7
    query: str = ""


class NarrativeBeatResponse(BaseModel):
    memory_id: int
    timestamp: str
    summary: str
    origin_node: Optional[str] = None
    emotion: Optional[str] = None


class NarrativeResponse(BaseModel):
    arc_type: str
    duration_days: int
    dominant_emotion: str
    key_insight: str
    lobe_signature: str
    beats: List[NarrativeBeatResponse]
    beats_by_origin: Dict[str, int]
    federation_status: str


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

    # Also write to PostgreSQL primary
    try:
        pg_storage.upsert_admission_key_pg(req.node_id, req.ed25519_public_key, now_ms)
    except Exception as exc:
        logger.warning("[hub] failed to upsert admission_keys in PG: %s", exc)

    payload = {
        "iss": "nima-hub",
        "sub": req.node_id,
        "user_id": req.node_id,
        "groups": [],
        "exp": int(time.time()) + NIMA_FEDERATION_JWT_TTL_SECS,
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

    exp = int(time.time()) + NIMA_FEDERATION_JWT_TTL_SECS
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

    # Convert string timestamp to unix int if needed
    ts = req.created_at
    if isinstance(ts, str):
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            ts = int(dt.timestamp() * 1000)
        except Exception:
            ts = int(time.time() * 1000)
    elif ts is None:
        ts = int(time.time() * 1000)

    # Prefer the leaf-supplied canonical `who` (e.g. "korben", "lilu",
    # "david") over `user_id` (which is the namespace, not the author).
    # Falling back to user_id keeps backward-compat for leaves on old
    # client code that don't send `who` yet.
    canonical_who = req.who or req.user_id

    # Use PostgreSQL storage
    try:
        hub_memory_id = pg_storage.ingest_memory(
            namespace=req.namespace,
            text=req.text,
            embedding_b64=req.embedding_b64,
            created_at=ts,
            origin_node=origin_node,
            origin_local_id=req.memory_id_local,
            user_id=canonical_who,
            layer=req.layer,
        )
    except Exception as exc:
        logger.warning("[hub] pg ingest failed, falling back to SQLite: %s", exc)
        # Fallback to original SQLite path
        conn = get_unified_conn(str(NIMA_DB_PATH))
        try:
            cur = conn.execute(
                "INSERT OR IGNORE INTO memory_nodes "
                "(namespace, text, embedding, created_at, origin_node, "
                "origin_local_id, federation_sync_status, who, layer) "
                "VALUES (?, ?, ?, ?, ?, ?, 'synced', ?, ?)",
                (req.namespace, req.text, embedding, ts, origin_node,
                 req.memory_id_local, canonical_who, req.layer),
            )
            conn.commit()
            if cur.lastrowid and cur.rowcount > 0:
                hub_memory_id = cur.lastrowid
            else:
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
    """Retrieve memories via pgvector cosine similarity from PostgreSQL.

    Namespace filter is derived from JWT claims (user_id + groups).
    """
    raw_user_id = claims.get("user_id", claims.get("sub", ""))
    raw_groups = claims.get("groups", [])
    if not isinstance(raw_user_id, str):
        raise HTTPException(
            status_code=403, detail="Invalid JWT: user_id/sub must be a string"
        )
    if not isinstance(raw_groups, list) or not all(
        isinstance(g, str) for g in raw_groups
    ):
        raise HTTPException(
            status_code=403,
            detail="Invalid JWT: groups must be a list of strings",
        )

    namespaces = {ns for ns in ({raw_user_id} | set(raw_groups)) if ns}
    if not namespaces:
        return RetrieveResponse(results=[], federation_status="hub")

    top_k = min(max(1, req.top_k), 100)

    from nima_core.federation.metrics import RetrieveTimer
    import nima_core.config as _cfg
    fetch_k = min(top_k * max(1, int(_cfg.NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER)), 100)
    with RetrieveTimer():
        return _retrieve_pg(req, namespaces, top_k, fetch_k)


def _retrieve_pg(req, namespaces, top_k, fetch_k):
    # Four-layer fallback chain — each tier degrades to the next on failure:
    #   1. RRF (hub_rrf)    — best recall: fuses vector + keyword + entity signals.
    #   2. PG vector        — graceful degradation when AGE/NER is unavailable.
    #   3. PG recent        — last resort when embeddings are not yet backfilled.
    #   4. SQLite           — covers total PG outage; served from the local DB.
    # record_retrieve_fallback("layer") is called whenever a tier fails so
    # operators can observe fallback rate via the /federation/metrics endpoint.
    from nima_core.federation.metrics import record_retrieve_fallback
    ranked: List[tuple] = []
    try:
        fused = hub_rrf.retrieve_hub_rrf(
            query=req.query,
            namespaces=namespaces,
            top_k=fetch_k,
            query_vec=req.query_vec,
        )
        if fused:
            fused_ids = [mid for (mid, _score) in fused]
            id_to_fscore = {mid: score for (mid, score) in fused}
            # Hydrate text + origin_node for the fused ids so the
            # downstream shape matches pg_storage.retrieve_memories_pg.
            try:
                hydrated = pg_storage.hydrate_memories_pg(fused_ids, namespaces)
                row_by_id = {r[0]: r for r in hydrated}
                ranked = [
                    (mid, row_by_id[mid][1], row_by_id[mid][2],
                     id_to_fscore.get(mid, 0.0))
                    for mid in fused_ids if mid in row_by_id
                ]
            except Exception as exc:
                logger.warning(
                    "[retrieve] hub_rrf hydrate failed: %s; falling back to vector", exc
                )
                record_retrieve_fallback("rrf")
                ranked = []
    except Exception as exc:
        logger.warning("[retrieve] hub_rrf failed: %s; falling back to vector", exc)
        record_retrieve_fallback("rrf")
        ranked = []

    if not ranked:
        try:
            ranked = pg_storage.retrieve_memories_pg(
                query=req.query,
                namespaces=namespaces,
                top_k=fetch_k,
                query_vec=req.query_vec,
            )
        except Exception as exc:
            logger.warning("[retrieve] PG vector search failed: %s; falling back to recent", exc)
            record_retrieve_fallback("pg_vector")
            ranked = []
            try:
                rows = pg_storage.get_recent_memories_pg(namespaces, top_k)
                ranked = [(r[0], r[1], r[2], 0.0) for r in rows]
            except Exception as exc2:
                logger.error("[retrieve] PG recent fallback also failed: %s", exc2)
                record_retrieve_fallback("pg_recent")
                # All PG paths failed — fall back to local SQLite retriever
                try:
                    retriever = _retriever_factory()
                    sqlite_ranked = retriever.retrieve(req.query, namespaces, fetch_k)
                    record_retrieve_fallback("sqlite")  # only after successful retrieval
                    if not sqlite_ranked:
                        return RetrieveResponse(results=[], federation_status="sqlite-fallback")
                    s_ids = [mid for (mid, _score) in sqlite_ranked]
                    s_id_to_score = {mid: score for (mid, score) in sqlite_ranked}
                    id_placeholders = ",".join("?" * len(s_ids))
                    ns_placeholders = ",".join("?" * len(namespaces))
                    s_conn = get_unified_conn(str(NIMA_DB_PATH))
                    try:
                        s_rows = s_conn.execute(
                            f"SELECT id, text, origin_node, embedding "  # noqa: S608
                            f"FROM memory_nodes "
                            f"WHERE id IN ({id_placeholders}) "
                            f"  AND namespace IN ({ns_placeholders}) "
                            f"  AND is_ghost = 0",
                            (*s_ids, *namespaces),
                        ).fetchall()
                    finally:
                        s_conn.close()
                    s_row_by_id = {r[0]: r for r in s_rows}
                    s_results: List[RetrieveResult] = []
                    s_embeddings_by_id: Dict[int, Optional[bytes]] = {}
                    for mid in s_ids:
                        r = s_row_by_id.get(mid)
                        if r is None:
                            continue
                        s_results.append(RetrieveResult(
                            id=r[0],
                            text=r[1],
                            score=s_id_to_score.get(mid, 0.0),
                            origin_node=r[2],
                        ))
                        s_embeddings_by_id[r[0]] = r[3]
                    import nima_core.config as _cfg
                    if bool(_cfg.NIMA_FEDERATION_DEDUP_ENABLED) and s_results:
                        from nima_core.federation.dedup import collapse_near_duplicates
                        from nima_core.federation.metrics import record_dedup_event
                        missing = sum(1 for e in s_embeddings_by_id.values() if not e)
                        if missing:
                            record_dedup_event("missing_embedding", missing)
                        try:
                            before = len(s_results)
                            s_results = collapse_near_duplicates(
                                s_results,
                                s_embeddings_by_id,
                                threshold=float(_cfg.NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD),
                            )
                            record_dedup_event("collapsed", before - len(s_results))
                        except Exception as dedup_exc:
                            logger.warning("[retrieve] sqlite fallback dedup failed: %s", dedup_exc)
                            record_dedup_event("exceptions")
                    s_results = s_results[:top_k]
                    return RetrieveResponse(results=s_results, federation_status="sqlite-fallback")
                except Exception as exc3:
                    logger.error("[retrieve] SQLite retriever fallback also failed: %s", exc3)
                    return RetrieveResponse(results=[], federation_status="hub-degraded")

    if not ranked:
        return RetrieveResponse(results=[], federation_status="hub")

    # Hydrate from PG
    ids = [mid for (mid, _text, _origin, _score) in ranked]
    id_to_score = {mid: score for (mid, _text, _origin, score) in ranked}

    try:
        rows = pg_storage.hydrate_memories_pg(ids, namespaces)
    except Exception as exc:
        logger.error("[retrieve] PG hydrate failed: %s", exc)
        return RetrieveResponse(results=[], federation_status="hub-degraded")

    row_by_id = {r[0]: r for r in rows}
    results: List[RetrieveResult] = []
    embeddings_by_id: Dict[int, Optional[bytes]] = {}

    for mid in ids:
        r = row_by_id.get(mid)
        if r is None:
            continue
        results.append(RetrieveResult(
            id=r[0],
            text=r[1],
            score=id_to_score.get(mid, 0.0),
            origin_node=r[2],
        ))
        embeddings_by_id[r[0]] = r[3]

    # Dedup if enabled
    import nima_core.config as _cfg
    dedup_enabled = bool(_cfg.NIMA_FEDERATION_DEDUP_ENABLED)
    if dedup_enabled and results:
        from nima_core.federation.dedup import collapse_near_duplicates
        from nima_core.federation.metrics import record_dedup_event
        missing_count = sum(1 for emb in embeddings_by_id.values() if not emb)
        if missing_count:
            record_dedup_event("missing_embedding", missing_count)
        try:
            before = len(results)
            results = collapse_near_duplicates(
                results,
                embeddings_by_id,
                threshold=float(_cfg.NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD),
            )
            record_dedup_event("collapsed", before - len(results))
        except Exception as exc:
            logger.warning("[retrieve] dedup failed: %s", exc)
            record_dedup_event("exceptions")

    results = results[:top_k]
    return RetrieveResponse(results=results, federation_status="hub")



@router.post("/pull", response_model=PullResponse)
def pull(
    req: PullRequest, claims: dict = Depends(verify_federation_jwt)
) -> PullResponse:
    """Hand a leaf the memories it hasn't seen yet (PostgreSQL)."""
    raw_user_id = claims.get("user_id", claims.get("sub", ""))
    raw_groups = claims.get("groups", [])
    if not isinstance(raw_user_id, str):
        raise HTTPException(
            status_code=403, detail="Invalid JWT: user_id/sub must be a string"
        )
    if not isinstance(raw_groups, list) or not all(
        isinstance(g, str) for g in raw_groups
    ):
        raise HTTPException(
            status_code=403,
            detail="Invalid JWT: groups must be a list of strings",
        )

    origin_node = raw_user_id
    namespaces = {ns for ns in ({raw_user_id} | set(raw_groups)) if ns}
    if not namespaces:
        return PullResponse(memories=[], next_cursor=req.cursor)

    limit = min(max(1, req.limit), 500)

    try:
        rows = pg_storage.pull_memories_pg(req.cursor, namespaces, origin_node, limit)
    except Exception as exc:
        logger.warning("[pull] PG failed, falling back to SQLite: %s", exc)
        conn = get_unified_conn(str(NIMA_DB_PATH))
        try:
            placeholders = ",".join("?" * len(namespaces))
            rows = conn.execute(
                f"SELECT id, namespace, text, origin_node, created_at, who, layer "  # noqa: S608
                f"FROM memory_nodes "
                f"WHERE id > ? AND namespace IN ({placeholders}) "
                f"  AND is_ghost=0 AND (origin_node IS NULL OR origin_node != ?) "
                f"ORDER BY id ASC LIMIT ?",
                (req.cursor, *namespaces, origin_node, limit),
            ).fetchall()
        finally:
            conn.close()

    memories = []
    for r in rows:
        created_at = r[4]
        if isinstance(created_at, datetime):
            created_at = int(created_at.timestamp() * 1000)
        elif isinstance(created_at, str):
            try:
                dt2 = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
                if dt2.tzinfo is None:
                    dt2 = dt2.replace(tzinfo=timezone.utc)
                created_at = int(dt2.timestamp() * 1000)
            except Exception:
                created_at = int(time.time() * 1000)
        # r[5] = who, r[6] = layer (added in PR for who-attribution fix)
        memories.append(PullMemory(
            hub_memory_id=r[0],
            namespace=r[1],
            text=r[2],
            origin_node=r[3],
            created_at=created_at,
            who=r[5] if len(r) > 5 else None,
            layer=r[6] if len(r) > 6 else None,
        ))

    next_cursor = memories[-1].hub_memory_id if memories else req.cursor
    return PullResponse(memories=memories, next_cursor=next_cursor)



@router.post("/forget", response_model=ForgetResponse)
def forget(
    req: ForgetRequest, claims: dict = Depends(verify_federation_jwt)
) -> ForgetResponse:
    """Delete a hub memory. Only the origin node may delete its own rows (PG)."""
    origin_node = claims["sub"]
    try:
        deleted = pg_storage.forget_memory_pg(req.hub_memory_id, origin_node)
    except Exception as exc:
        logger.warning("[forget] PG delete failed, falling back to SQLite: %s", exc)
        # Fallback: check ownership in SQLite then delete
        try:
            conn = get_unified_conn(str(NIMA_DB_PATH))
            try:
                row = conn.execute(
                    "SELECT origin_node FROM memory_nodes WHERE id=?",
                    (req.hub_memory_id,),
                ).fetchone()
                if row is None or row[0] != origin_node:
                    raise HTTPException(
                        status_code=404,
                        detail="Memory not found or not owned by this node",
                    )
                conn.execute(
                    "DELETE FROM memory_nodes WHERE id=? AND origin_node=?",
                    (req.hub_memory_id, origin_node),
                )
                conn.commit()
            finally:
                conn.close()
        except HTTPException:
            raise
        except Exception as sqlite_exc:
            logger.error("[forget] SQLite fallback delete failed: %s", sqlite_exc)
            raise HTTPException(status_code=503, detail="Storage unavailable")
        return ForgetResponse(status="deleted")
    if not deleted:
        raise HTTPException(
            status_code=404, detail="Memory not found or not owned by this node"
        )
    return ForgetResponse(status="deleted")



@router.post("/revoke", response_model=RevokeResponse)
def revoke(
    req: RevokeRequest, claims: dict = Depends(verify_federation_jwt)
) -> RevokeResponse:
    """Revoke a leaf node. Admin-only (PG)."""
    caller = claims.get("sub", "")
    if caller != "nima-hub-admin" and caller != _ADMIN_NODE_ID:
        raise HTTPException(status_code=403, detail="Admin access required")
    now_ms = int(time.time() * 1000)
    try:
        pg_storage.revoke_node_pg(req.node_id, now_ms)
    except Exception as exc:
        logger.warning("[hub] pg revoke failed, falling back to SQLite: %s", exc)
        conn = get_unified_conn(str(NIMA_DB_PATH))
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
    try:
        group_list = pg_storage.get_user_groups_pg(user_id)
    except Exception as exc:
        logger.warning("[groups] PG failed, falling back to SQLite: %s", exc)
        conn = get_unified_conn(str(NIMA_DB_PATH))
        try:
            rows = conn.execute(
                "SELECT group_namespace FROM user_groups WHERE user_id=?",
                (user_id,),
            ).fetchall()
            group_list = [r[0] for r in rows]
        except Exception:
            group_list = []
        finally:
            conn.close()
    return GroupsResponse(groups=group_list)


@router.get("/metrics")
def metrics(claims: dict = Depends(verify_federation_jwt)) -> dict:
    """Return hub-side observability snapshot as JSON (RFC §Phase 4).

    federation_hub_rows_by_origin is now read from PostgreSQL so it
    reflects the actual hub aggregate, not the SQLite fallback view.
    All latency ring buffers and auth counters remain in-process.
    Falls back to SQLite if PG is unavailable.
    """
    import nima_core.config as _cfg
    from nima_core.federation.metrics import snapshot

    # Try PG for the rows-by-origin gauge; fall back to SQLite so the
    # endpoint never returns 500 during a PG outage.
    try:
        rows_by_origin = pg_storage.hub_rows_by_origin_pg()
    except Exception as exc:
        logger.warning("[metrics] PG rows-by-origin failed, falling back to SQLite: %s", exc)
        try:
            conn = get_unified_conn(str(NIMA_DB_PATH))
            try:
                from nima_core.federation.metrics import hub_rows_by_origin
                rows_by_origin = hub_rows_by_origin(conn)
            finally:
                conn.close()
        except Exception as sqlite_exc:
            logger.error("[metrics] SQLite rows-by-origin fallback failed: %s", sqlite_exc)
            rows_by_origin = {"__unavailable": True}

    conn = get_unified_conn(str(NIMA_DB_PATH))
    try:
        result = snapshot(conn)
    finally:
        conn.close()

    result["federation_hub_rows_by_origin"] = rows_by_origin
    return result


@router.post("/narrative", response_model=NarrativeResponse)
def narrative(
    req: NarrativeRequest, claims: dict = Depends(verify_federation_jwt)
) -> NarrativeResponse:
    """Synthesize a cross-device narrative arc from the hub aggregate.

    Runs the single-node TemporalNarrativeSynthesizer over a
    JWT-scoped, time-windowed slice of memory_nodes. Two memory
    selection paths:

    - ``req.query == ""`` → recency SQL (newest 500 in window).
    - ``req.query != ""`` → RRF retriever top_k=100 filtered by
      ``since_ts`` (added in a follow-up task).

    Namespace filter is derived from JWT claims — the request body
    never overrides it. Never 500s: every failure path returns 200
    with a shaped ``federation_status`` field.
    """
    from nima_core.federation.metrics import NarrativeTimer
    with NarrativeTimer():
        return _narrative_impl(req, claims)


def _narrative_empty(status: str, insight: Optional[str] = None) -> NarrativeResponse:
    """Build a well-formed empty narrative response for early-return paths."""
    return NarrativeResponse(
        arc_type="insufficient_data",
        duration_days=0,
        dominant_emotion="neutral",
        key_insight=insight or "Not enough memories to synthesize a narrative arc.",
        lobe_signature="none",
        beats=[],
        beats_by_origin={},
        federation_status=status,
    )


def _narrative_impl(req: NarrativeRequest, claims: dict) -> NarrativeResponse:
    import nima_core.config as _cfg
    from nima_core.federation.metrics import record_narrative_event

    # Validate claim shapes — same pattern as /retrieve and /pull.
    raw_user_id = claims.get("user_id", claims.get("sub", ""))
    raw_groups = claims.get("groups", [])
    if not isinstance(raw_user_id, str):
        raise HTTPException(
            status_code=403, detail="Invalid JWT: user_id/sub must be a string"
        )
    if not isinstance(raw_groups, list) or not all(
        isinstance(g, str) for g in raw_groups
    ):
        raise HTTPException(
            status_code=403, detail="Invalid JWT: groups must be a list of strings"
        )

    namespaces = {ns for ns in ({raw_user_id} | set(raw_groups)) if ns}
    if not namespaces:
        record_narrative_event("insufficient_data")
        return _narrative_empty("insufficient_data")

    # Clamp window. No error on pathological inputs — silently bound.
    window_days = max(1, min(int(req.window_days), 90))
    since_ts = int((time.time() - window_days * 86400) * 1000)

    rows: List[tuple] = []
    if req.query:
        ranked = []
        try:
            ranked = pg_storage.retrieve_memories_pg(req.query, namespaces, top_k=100)
        except Exception as exc:
            logger.warning(
                "[federation] narrative PG vector search failed for user=%r: %s; "
                "falling back to recency slice",
                raw_user_id, exc,
            )
            # PG unavailable — try SQLite retriever for query path
            try:
                retriever = _retriever_factory()
                sqlite_ranked = retriever.retrieve(req.query, namespaces, 100)
                if sqlite_ranked:
                    sqlite_ids = [mid for (mid, _score) in sqlite_ranked]
                    since_ts_sec = since_ts // 1000
                    id_placeholders = ",".join("?" * len(sqlite_ids))
                    ns_placeholders = ",".join("?" * len(namespaces))
                    _conn = get_unified_conn(str(NIMA_DB_PATH))
                    try:
                        _rows = _conn.execute(
                            f"SELECT id, text, created_at, origin_node "  # noqa: S608
                            f"FROM memory_nodes "
                            f"WHERE id IN ({id_placeholders}) "
                            f"  AND namespace IN ({ns_placeholders}) "
                            f"  AND is_ghost = 0 AND created_at >= ?",
                            (*sqlite_ids, *namespaces, since_ts_sec),
                        ).fetchall()
                    finally:
                        _conn.close()
                    id_to_row = {r[0]: r for r in _rows}
                    rows = [id_to_row[mid] for mid in sqlite_ids if mid in id_to_row]
            except Exception as exc2:
                logger.warning("[narrative] SQLite retriever fallback failed: %s", exc2)
        if ranked:
            ids = [mid for (mid, _text, _origin, _score) in ranked]
            try:
                row_by_id = pg_storage.get_narrative_memories_by_ids_pg(
                    ids, namespaces, since_ts
                )
                rows = [row_by_id[mid] for mid in ids if mid in row_by_id]
            except Exception as exc:
                logger.warning("[narrative] PG hydrate failed: %s", exc)

    if not rows:
        try:
            rows = pg_storage.get_narrative_memories_pg(namespaces, since_ts)
        except Exception as exc:
            logger.warning(
                "[narrative] PG recency failed for user=%r: %s; falling back to SQLite",
                raw_user_id, exc,
            )
            conn = get_unified_conn(str(NIMA_DB_PATH))
            try:
                placeholders = ",".join("?" * len(namespaces))
                # SQLite memory_nodes stores created_at in seconds (not ms);
                # since_ts is in ms so divide down for the comparison.
                since_ts_sec = since_ts // 1000
                rows = conn.execute(
                    f"SELECT id, text, created_at, origin_node "  # noqa: S608
                    f"FROM memory_nodes "
                    f"WHERE namespace IN ({placeholders}) "
                    f"  AND is_ghost = 0 AND created_at >= ? "
                    f"ORDER BY created_at DESC LIMIT 500",
                    (*namespaces, since_ts_sec),
                ).fetchall()
            finally:
                conn.close()

    if not rows:
        record_narrative_event("insufficient_data")
        return _narrative_empty("insufficient_data")

    beats_by_origin: Dict[str, int] = {}
    origin_by_id: Dict[int, Optional[str]] = {}
    memories: List[dict] = []
    for mid, text, created_at, origin_node in rows:
        key = origin_node or "<local>"
        beats_by_origin[key] = beats_by_origin.get(key, 0) + 1
        origin_by_id[mid] = origin_node
        memories.append({
            "id": mid,
            "text": text,
            "created_at": created_at,
            "domains": [],
            "dominant_emotion": None,
        })

    try:
        from nima_core.cognition.temporal_narrative import TemporalNarrativeSynthesizer
        synth = TemporalNarrativeSynthesizer()
        arc = synth.synthesize(memories)
    except Exception as exc:
        logger.warning(
            "[federation] narrative synthesis failed for user=%r: %s",
            raw_user_id, exc,
        )
        record_narrative_event("hub-degraded")
        return _narrative_empty(
            "hub-degraded",
            insight="Narrative synthesis temporarily unavailable.",
        )

    if arc.arc_type == "insufficient_data":
        record_narrative_event("insufficient_data")
        return _narrative_empty("insufficient_data", insight=arc.key_insight)

    beat_responses = [
        NarrativeBeatResponse(
            memory_id=b.memory_id,
            timestamp=b.timestamp.isoformat(),
            summary=b.summary,
            origin_node=origin_by_id.get(b.memory_id),
            emotion=b.emotion,
        )
        for b in arc.beats
    ]

    record_narrative_event("hub")
    return NarrativeResponse(
        arc_type=arc.arc_type,
        duration_days=arc.duration_days,
        dominant_emotion=arc.dominant_emotion,
        key_insight=arc.key_insight,
        lobe_signature=arc.lobe_signature,
        beats=beat_responses,
        beats_by_origin=beats_by_origin,
        federation_status="hub",
    )


# ── Graph (Apache AGE) endpoints ─────────────────────────────────────────────


def _namespaces_from_claims(claims: dict) -> set:
    """Reproduce the namespace derivation used by /retrieve and /pull."""
    raw_user_id = claims.get("user_id", claims.get("sub", ""))
    raw_groups = claims.get("groups", [])
    if not isinstance(raw_user_id, str):
        raise HTTPException(
            status_code=403, detail="Invalid JWT: user_id/sub must be a string"
        )
    if not isinstance(raw_groups, list) or not all(
        isinstance(g, str) for g in raw_groups
    ):
        raise HTTPException(
            status_code=403, detail="Invalid JWT: groups must be a list of strings"
        )
    return {ns for ns in ({raw_user_id} | set(raw_groups)) if ns}


@router.get("/graph/entities")
def graph_entities(claims: dict = Depends(verify_federation_jwt)) -> dict:
    """Return top entities mentioned in caller's hub memories."""
    namespaces = _namespaces_from_claims(claims)
    if not namespaces:
        return {"entities": [], "federation_status": "hub"}
    try:
        rows = pg_graph.get_entity_mentions(namespaces, limit=50)
    except Exception as exc:
        logger.warning("[graph/entities] failed: %s", exc)
        return {"entities": [], "federation_status": "hub-degraded"}
    return {
        "entities": [
            {"name": name, "type": etype, "mentions": count}
            for (name, etype, count) in rows
        ],
        "federation_status": "hub",
    }


@router.get("/graph/neighbors/{entity_name}")
def graph_neighbors(
    entity_name: str, claims: dict = Depends(verify_federation_jwt)
) -> dict:
    """Return entities related to the given entity in caller's namespace."""
    namespaces = _namespaces_from_claims(claims)
    if not namespaces:
        return {"entity": entity_name, "neighbors": [], "federation_status": "hub"}
    try:
        rows = pg_graph.get_entity_neighbors(entity_name, namespaces, limit=20)
    except Exception as exc:
        logger.warning("[graph/neighbors] failed: %s", exc)
        return {
            "entity": entity_name,
            "neighbors": [],
            "federation_status": "hub-degraded",
        }
    return {
        "entity": entity_name,
        "neighbors": [
            {"name": name, "type": etype, "relation": rel}
            for (name, etype, rel) in rows
        ],
        "federation_status": "hub",
    }


@router.get("/graph/cross_device")
def graph_cross_device(claims: dict = Depends(verify_federation_jwt)) -> dict:
    """Return entities mentioned by multiple leaf nodes (admin only)."""
    caller = claims.get("sub", "")
    if caller not in {"nima-hub-admin", _ADMIN_NODE_ID}:
        raise HTTPException(status_code=403, detail="Admin access required")
    try:
        rows = pg_graph.get_cross_device_entities(limit=20)
    except Exception as exc:
        logger.warning("[graph/cross_device] failed: %s", exc)
        return {"entities": [], "federation_status": "hub-degraded"}
    return {
        "entities": [
            {
                "name": name,
                "type": etype,
                "node_count": count,
                "nodes": nodes,
            }
            for (name, etype, count, nodes) in rows
        ],
        "federation_status": "hub",
    }
