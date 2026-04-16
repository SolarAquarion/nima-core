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
from typing import Dict, List, Optional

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


def _build_retriever():
    """Construct an RRFRetriever bound to the hub DB.

    Module-level factory so tests can monkeypatch it with a fake that
    doesn't require bootstrapping the full cognition stack. The import
    is lazy so `nima_core.federation.hub_endpoints` stays cheap to
    import from the admin mint CLI and other surfaces that don't want
    to pay the RRFRetriever startup cost.
    """
    from nima_core.cognition.rrf_retriever import RRFRetriever
    return RRFRetriever(graph_db=NIMA_DB_PATH, fts_db=NIMA_DB_PATH)


_retriever_factory = _build_retriever


@router.post("/retrieve", response_model=RetrieveResponse)
def retrieve(
    req: RetrieveRequest, claims: dict = Depends(verify_federation_jwt)
) -> RetrieveResponse:
    """Retrieve memories via full RRF fusion over the hub's aggregate.

    PR6: the prior implementation ignored ``req.query`` and returned an
    arbitrary ``LIMIT ?`` slice over the caller's namespaces — the
    provisioning script's sync test flagged this as non-deterministic.
    This now runs the full multi-signal ``RRFRetriever`` with the JWT
    namespaces as a fail-closed filter. The query string is honored,
    results are ranked, and federation retrieval is actually useful.

    Namespace filter is derived from JWT claims (``user_id`` + ``groups``)
    — the request body cannot override it.
    """
    # Validate claim shapes BEFORE deriving the namespace set.
    # A malformed `groups` claim (e.g., a bare string "sales" instead
    # of ["sales"]) would be iterated character-by-character by
    # `set(...)`, producing `{'s','a','l','e'}` — garbage namespaces
    # that bypass the tenant boundary. A non-string `user_id` would
    # end up as a non-string namespace which RRFRetriever rejects
    # with ValueError, which the retriever try/except below would
    # downgrade to a "hub-degraded" 200. Neither is acceptable for a
    # claim that defines tenant scope: fail closed with 403 up front.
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
    user_id = raw_user_id  # for the warning log below

    if not namespaces:
        return RetrieveResponse(results=[], federation_status="hub")

    # Clamp top_k so a pathological caller can't exhaust the SQLite
    # variable limit (SQLITE_LIMIT_VARIABLE_NUMBER defaults to 999)
    # or hammer the retriever with an unreasonable fanout. 100 is
    # well above any sensible UI page size and leaves headroom for
    # the per-id + per-namespace placeholders in the hydration query.
    top_k = min(max(1, req.top_k), 100)

    # Dedup widens the fetch window so that after collapse we can
    # still return `top_k` rows. Knobs are read through the config
    # module so env overrides at test time take effect.
    import nima_core.config as _cfg
    dedup_enabled = bool(_cfg.NIMA_FEDERATION_DEDUP_ENABLED)
    if dedup_enabled:
        multiplier = max(1, int(_cfg.NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER))
        fetch_k = min(top_k * multiplier, 100)
    else:
        fetch_k = top_k

    # Run the full multi-signal retriever. Namespaces are enforced
    # in the SQL of every signal inside retriever.retrieve(), so the
    # returned (id, score) tuples are already tenant-scoped.
    #
    # The RetrieveTimer wraps both the retriever call AND the post-
    # retrieve dedup block so federation_retrieve_latency_ms captures
    # total /retrieve latency, not just the raw retriever. This matters
    # for rollout: a regression in the dedup hot path needs to be
    # visible in the same metric operators already watch.
    from nima_core.federation.metrics import RetrieveTimer
    with RetrieveTimer():
        degraded = False
        try:
            retriever = _retriever_factory()
            ranked = retriever.retrieve(
                query=req.query,
                namespaces=namespaces,
                top_k=fetch_k,
            )
        except Exception as exc:
            logger.warning(
                "[federation] retriever failed for user=%r: %s; "
                "falling back to namespace-scoped recent slice",
                user_id, exc,
            )
            ranked = []
            degraded = True

        if degraded:
            # The retriever raised (e.g., missing FTS5 extensions in
            # an unusual hub deploy). Hand back a namespace-scoped
            # recent slice so the leaf operator still sees *something*
            # during first-sync diagnostics. An empty `ranked` from a
            # healthy retriever is NOT treated as a failure — a
            # genuine no-hit query below returns an empty results
            # list with the normal "hub" status, preserving the
            # "/retrieve honors the query" contract.
            conn = get_unified_conn(str(NIMA_DB_PATH))
            try:
                placeholders = ",".join("?" * len(namespaces))
                rows = conn.execute(
                    f"SELECT id, text, origin_node FROM memory_nodes "  # noqa: S608
                    f"WHERE namespace IN ({placeholders}) AND is_ghost=0 "
                    f"ORDER BY id DESC LIMIT ?",
                    (*namespaces, top_k),
                ).fetchall()
            finally:
                conn.close()
            results = [
                RetrieveResult(id=r[0], text=r[1], score=0.0, origin_node=r[2])
                for r in rows
            ]
            return RetrieveResponse(results=results, federation_status="hub-degraded")

        if not ranked:
            # Healthy retriever, genuine no-hit — empty results with
            # the normal status, not the degraded slice.
            return RetrieveResponse(results=[], federation_status="hub")

        # Hydrate (id, score) tuples into RetrieveResult rows. We
        # fetch text + origin_node + embedding in one IN (...) query
        # and preserve the ranking order from the retriever.
        ids = [mid for (mid, _score) in ranked]
        id_to_score = {mid: score for (mid, score) in ranked}

        # Defense-in-depth: reapply namespace and is_ghost filters on
        # the hydration SELECT. The retriever already enforces these
        # per-signal, but if a row is ghosted or re-namespaced
        # between ranking and hydration, this recheck keeps the
        # endpoint fail-closed.
        conn = get_unified_conn(str(NIMA_DB_PATH))
        try:
            id_placeholders = ",".join("?" * len(ids))
            ns_placeholders = ",".join("?" * len(namespaces))
            rows = conn.execute(
                f"SELECT id, text, origin_node, embedding "  # noqa: S608
                f"FROM memory_nodes "
                f"WHERE id IN ({id_placeholders}) "
                f"AND namespace IN ({ns_placeholders}) "
                f"AND is_ghost=0",
                (*ids, *namespaces),
            ).fetchall()
        finally:
            conn.close()

        row_by_id = {r[0]: r for r in rows}
        results: List[RetrieveResult] = []
        embeddings_by_id: Dict[int, Optional[bytes]] = {}
        for mid in ids:
            r = row_by_id.get(mid)
            if r is None:
                continue  # row vanished between retrieve and hydrate
            results.append(
                RetrieveResult(
                    id=r[0],
                    text=r[1],
                    score=id_to_score.get(mid, 0.0),
                    origin_node=r[2],
                )
            )
            embeddings_by_id[r[0]] = r[3]

        if dedup_enabled and results:
            from nima_core.federation.dedup import collapse_near_duplicates
            from nima_core.federation.metrics import record_dedup_event
            # Count rows that couldn't be compared — only meaningful
            # when dedup is enabled. If dedup is off, a missing
            # embedding has no consequence so the counter stays quiet.
            missing_count = sum(
                1 for emb in embeddings_by_id.values() if not emb
            )
            if missing_count:
                record_dedup_event("missing_embedding", missing_count)
            try:
                before = len(results)
                results = collapse_near_duplicates(
                    results,
                    embeddings_by_id,
                    threshold=float(
                        _cfg.NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD
                    ),
                )
                record_dedup_event("collapsed", before - len(results))
            except Exception as exc:
                logger.warning(
                    "[federation] dedup collapse failed for user=%r: %s; "
                    "returning un-collapsed results",
                    user_id, exc,
                )
                record_dedup_event("exceptions")

        # Trim back to the clamped top_k — not req.top_k — so a
        # pathological caller that asked for top_k=0 or top_k=10000
        # can't bypass the earlier [1, 100] clamp.
        results = results[:top_k]
        return RetrieveResponse(results=results, federation_status="hub")


@router.post("/pull", response_model=PullResponse)
def pull(
    req: PullRequest, claims: dict = Depends(verify_federation_jwt)
) -> PullResponse:
    """Hand a leaf the memories it hasn't seen yet.

    Returns rows where ``id > cursor`` AND ``namespace`` is in the
    caller's JWT-derived namespace set, ordered by ``id ASC``. The
    leaf uses the returned ``next_cursor`` as the ``cursor`` on its
    next pull. Rows whose ``origin_node`` matches the caller's
    ``sub`` claim are excluded so a leaf never pulls its own pushed
    rows back (the unique ``(origin_node, origin_local_id)`` index
    from PR4 would also make that a no-op, but filtering server-side
    saves a round trip of useless rows).

    Namespace shape is validated the same way ``/retrieve`` does:
    malformed claims fail closed with 403 instead of being coerced
    into garbage namespace sets.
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

    # Derive origin_node from the already-validated raw_user_id instead
    # of pulling claims["sub"] unchecked — a non-string sub would otherwise
    # land in the SQL parameter tuple and corrupt leaf-side uniqueness.
    origin_node = raw_user_id
    namespaces = {ns for ns in ({raw_user_id} | set(raw_groups)) if ns}

    if not namespaces:
        return PullResponse(memories=[], next_cursor=req.cursor)

    # Clamp limit the same way /retrieve clamps top_k so a caller
    # can't exhaust SQLITE_LIMIT_VARIABLE_NUMBER or pull a
    # pathological payload in a single round trip.
    limit = min(max(1, req.limit), 500)

    conn = get_unified_conn(str(NIMA_DB_PATH))
    try:
        placeholders = ",".join("?" * len(namespaces))
        rows = conn.execute(
            f"SELECT id, namespace, text, origin_node, created_at "  # noqa: S608
            f"FROM memory_nodes "
            f"WHERE id > ? "
            f"  AND namespace IN ({placeholders}) "
            f"  AND is_ghost = 0 "
            f"  AND (origin_node IS NULL OR origin_node != ?) "
            f"ORDER BY id ASC LIMIT ?",
            (req.cursor, *namespaces, origin_node, limit),
        ).fetchall()
    finally:
        conn.close()

    memories = [
        PullMemory(
            hub_memory_id=r[0],
            namespace=r[1],
            text=r[2],
            origin_node=r[3],
            created_at=r[4],
        )
        for r in rows
    ]
    next_cursor = memories[-1].hub_memory_id if memories else req.cursor
    return PullResponse(memories=memories, next_cursor=next_cursor)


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


@router.get("/metrics")
def metrics(claims: dict = Depends(verify_federation_jwt)) -> dict:
    """Return hub-side observability snapshot as JSON (RFC §Phase 4).

    Signals:

    - ``federation_hub_rows_by_origin`` — row count grouped by
      ``origin_node`` (the leaf that pushed them). Fresh at scrape
      time, derived from ``memory_nodes`` directly. See
      ``nima_core.federation.metrics`` for why the RFC's
      ``federation_sync_rows_pending`` name was dropped.
    - ``federation_retrieve_latency_ms`` — in-memory ring buffer
      summary: sample count + p50 + p95 + max over the most recent
      ~512 /retrieve calls.
    - ``federation_auth_failures_total`` — rolling auth-failure
      counters, keyed by reason (``missing_header``, ``revoked``,
      ``expired``, ``invalid``).

    Auth is the same JWT dependency every other endpoint uses —
    any admitted leaf can scrape, which is fine because the body
    contains only aggregate counts, not memory text.

    Uses a plain stdlib ``sqlite3`` connection instead of
    ``get_unified_conn`` so a high-frequency scrape doesn't re-run
    the schema-migration checks on every call.
    """
    import sqlite3 as _sqlite3
    import nima_core.config as _cfg
    from nima_core.federation.metrics import snapshot

    # Read NIMA_DB_PATH dynamically from the config module so tests can
    # monkeypatch cfg.NIMA_DB_PATH without reaching into this module's
    # bound name.
    conn = _sqlite3.connect(str(_cfg.NIMA_DB_PATH))
    try:
        return snapshot(conn)
    finally:
        conn.close()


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
    import sqlite3 as _sqlite3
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
    since_ts = int(time.time()) - window_days * 86400

    # Memory selection — uses a single sqlite3 connection that covers
    # both the query-path hydration and the recency fallback. Plain
    # sqlite3.connect (not get_unified_conn) so we don't re-run schema
    # migration on every read request — matches the /metrics pattern.
    rows: List[tuple] = []
    conn = _sqlite3.connect(str(_cfg.NIMA_DB_PATH))
    try:
        if req.query:
            # Query path: run the hub's RRFRetriever, then hydrate + time-filter.
            ranked = None
            try:
                retriever = _retriever_factory()
                ranked = retriever.retrieve(
                    query=req.query, namespaces=namespaces, top_k=100
                )
            except Exception as exc:
                # Broad except is intentional ("never 500s"). The
                # exception type is included in the log so an operator
                # can tell a retriever-config failure (missing FTS5,
                # bad namespace schema) apart from a transient error.
                logger.warning(
                    "[federation] narrative retriever failed for user=%r: "
                    "%s: %s; falling back to recency slice",
                    raw_user_id, type(exc).__name__, exc,
                )
                ranked = None

            if ranked:
                ids = [mid for (mid, _score) in ranked]
                id_placeholders = ",".join("?" * len(ids))
                ns_placeholders = ",".join("?" * len(namespaces))
                hydrated = conn.execute(
                    f"SELECT id, text, created_at, origin_node "  # noqa: S608
                    f"FROM memory_nodes "
                    f"WHERE id IN ({id_placeholders}) "
                    f"  AND namespace IN ({ns_placeholders}) "
                    f"  AND is_ghost = 0 "
                    f"  AND created_at >= ?",
                    (*ids, *namespaces, since_ts),
                ).fetchall()
                row_by_id = {r[0]: r for r in hydrated}
                rows = [row_by_id[mid] for mid in ids if mid in row_by_id]

        if not rows:
            # Either: no query, retriever failed (ranked is None), or
            # query returned zero rows after filtering. Fall through to
            # the recency slice so the caller still gets an arc.
            placeholders = ",".join("?" * len(namespaces))
            rows = conn.execute(
                f"SELECT id, text, created_at, origin_node "  # noqa: S608
                f"FROM memory_nodes "
                f"WHERE namespace IN ({placeholders}) "
                f"  AND is_ghost = 0 "
                f"  AND created_at >= ? "
                f"ORDER BY created_at DESC LIMIT 500",
                (*namespaces, since_ts),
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
