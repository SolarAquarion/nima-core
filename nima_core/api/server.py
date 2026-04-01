#!/usr/bin/env python3
"""
NIMA 2.0 — Local FastAPI Server
================================
Thin HTTP wrapper around NIMA's unified query and capture logic.
Runs on port 8766. Called exclusively by the OpenClaw plugin.

Endpoints:
  POST /retrieve          — query memories (hebbian_rrf default)
  POST /memorize          — persist conversation turn to unified nima.db
  GET  /profile/{user_id} — return structured user profile (or best-effort from graph)
  GET  /health            — liveness check

NIMA 2.0: Uses unified SQLite database (nima.db) with sqlite-vec and GraphQLite extensions.
Legacy LadybugDB support removed.

Author: Stella <stella@nova.ai>
Co-Authored-By: Nova <nova@nova.ai>
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

# ── Path bootstrap ─────────────────────────────────────────────────────────────
# Allow importing nima_core modules without install
_repo_root = Path(__file__).parent.parent.parent
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

_recall_hook_dir = (
    Path.home()
    / ".openclaw"
    / "workspace"
    / "nima-core"
    / "openclaw_hooks"
    / "nima-recall-live"
)
if str(_recall_hook_dir) not in sys.path:
    sys.path.insert(0, str(_recall_hook_dir))

from nima_core.config import (  # noqa: E402
    NIMA_DB_PATH,
    NIMA_HOME,
    NIMA_LOG_LEVEL,
)
from nima_core.storage.unified_db import get_unified_conn, unified_retrieve

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=getattr(logging, NIMA_LOG_LEVEL, logging.INFO),
    format="%(asctime)s [nima-api] %(levelname)s %(message)s",
)
logger = logging.getLogger("nima.api")

# ── FastAPI app ────────────────────────────────────────────────────────────────
app = FastAPI(
    title="NIMA Memory API",
    description="Local memory API for NIMA 2.0 OpenClaw plugin",
    version="3.2.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:*", "http://127.0.0.1:*"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

# ── Pydantic schemas ───────────────────────────────────────────────────────────


class RetrieveRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    topK: int = Field(default=7, ge=1, le=50)
    types: List[str] = Field(
        default=["episodic", "semantic", "profile", "case", "skill"],
    )
    method: str = Field(default="hebbian_rrf")
    userId: Optional[str] = None
    tool_name: Optional[str] = (
        None  # Phase 3: filter by tool name from tool_call_memories
    )


class MessageItem(BaseModel):
    role: str  # "user" | "assistant"
    content: str
    who: Optional[str] = None


class ToolCallItem(BaseModel):
    tool: str
    params: Optional[Dict[str, Any]] = None
    result: Optional[Any] = None
    success: bool = True
    timestamp: Optional[int] = None


class MemorizeRequest(BaseModel):
    messages: List[MessageItem]
    toolCalls: List[ToolCallItem] = Field(default_factory=list)
    userId: Optional[str] = None
    sessionKey: Optional[str] = None
    conversationId: Optional[str] = None
    boundaryDetection: bool = False  # Phase 8: enable conversation boundary detection
    sessionEnded: bool = False  # Phase 8: force flush on session end
    workspacePath: Optional[str] = (
        None  # Phase 9: workspace/project location for "where is it?" queries
    )


class MemoryResult(BaseModel):
    turn_id: str
    timestamp: int
    who: str
    layer: str
    summary: str
    text: str
    score: float
    strength: float = 1.0
    is_ghost: bool = False


class RetrieveResponse(BaseModel):
    memories: List[MemoryResult]
    count: int
    query: str
    method: str
    elapsed_ms: float
    profile_summary: Optional[str] = None  # Phase 5: compressed profile context


class MemorizeResponse(BaseModel):
    ok: bool
    stored: bool
    message: str
    elapsed_ms: float


class ProfileResponse(BaseModel):
    user_id: str
    facts: List[Dict[str, Any]]
    preferences: Dict[str, Any]
    relationship_graph: Dict[str, str]
    version: int
    updated_at: str


# ── Retrieve endpoint ──────────────────────────────────────────────────────────


@app.post("/retrieve", response_model=RetrieveResponse)
async def retrieve(req: RetrieveRequest) -> RetrieveResponse:
    """
    Query NIMA memory using unified_db (sqlite-vec + FTS5 + Hebbian RRF).
    NIMA 2.0: Uses unified nima.db with native extensions.
    """
    t0 = time.monotonic()

    try:
        from nima_core.embeddings import embed

        # Get unified DB connection
        conn = get_unified_conn()

        # Get query embedding for vector search
        query_vec = embed(req.query) if req.query else None

        # Use unified_retrieve (RRF fusion of vector + FTS5)
        raw_results = unified_retrieve(
            conn,
            query_text=req.query,
            query_vec=query_vec,
            limit=req.topK * 3,  # Get extra for filtering
        )

        # Optional: filter by memory type (layer) if types specified
        if req.types:
            type_map = _build_type_filter(req.types)
            raw_results = [r for r in raw_results if _matches_type(r, type_map)]

        # Phase 3: optional tool_name filter — keep only memories linked to that tool
        if req.tool_name:
            raw_results = _filter_by_tool_name(raw_results, req.tool_name)

        # Phase 7: cross-encoder reranking when method="rerank"
        if req.method == "rerank" and len(raw_results) > 1:
            raw_results = _rerank_results(req.query, raw_results, req.topK)

        memories = [_to_memory_result(r) for r in raw_results[: req.topK]]
        elapsed = (time.monotonic() - t0) * 1000

        logger.info(
            "retrieve: query=%r topK=%d found=%d method=%s elapsed=%.1fms",
            req.query[:50],
            req.topK,
            len(memories),
            req.method,
            elapsed,
        )

        # Phase 5: inject profile summary if userId is provided
        profile_summary: Optional[str] = None
        if req.userId:
            try:
                from nima_core.cognition.profile_manager import ProfileManager

                profile_summary = ProfileManager().get_summary(req.userId, max_facts=5)
            except (ImportError, LookupError, RuntimeError, ValueError):
                pass

        return RetrieveResponse(
            memories=memories,
            count=len(memories),
            query=req.query,
            method=req.method,
            elapsed_ms=round(elapsed, 2),
            profile_summary=profile_summary or None,
        )

    except ImportError as exc:
        logger.error("retrieve: ladybug_recall import failed: %s", exc)
        raise HTTPException(
            status_code=503, detail=f"Memory backend unavailable: {exc}"
        )
    except Exception as exc:
        logger.error("retrieve: unexpected error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))


# ── Memorize endpoint ──────────────────────────────────────────────────────────


@app.post("/memorize", response_model=MemorizeResponse)
async def memorize(req: MemorizeRequest) -> MemorizeResponse:
    """
    Persist a conversation turn to graph.sqlite (and LadybugDB if enabled).
    Reuses the same storage logic as the nima-memory plugin.
    """
    t0 = time.monotonic()

    try:
        # Phase 8: boundary detection — only crystallize when topic is complete
        if req.boundaryDetection and req.conversationId:
            stored = await _store_with_boundary(req)
        else:
            stored = await _store_turn(req)

        elapsed = (time.monotonic() - t0) * 1000

        logger.info(
            "memorize: msgs=%d toolCalls=%d stored=%s elapsed=%.1fms",
            len(req.messages),
            len(req.toolCalls),
            stored,
            elapsed,
        )

        return MemorizeResponse(
            ok=True,
            stored=stored,
            message="Stored" if stored else "Skipped (filtered)",
            elapsed_ms=round(elapsed, 2),
        )

    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
        logger.error("memorize: error: %s", exc, exc_info=True)
        elapsed = (time.monotonic() - t0) * 1000
        return MemorizeResponse(
            ok=False,
            stored=False,
            message=str(exc),
            elapsed_ms=round(elapsed, 2),
        )


# ── Profile endpoint ───────────────────────────────────────────────────────────


@app.get("/profile/{user_id}", response_model=ProfileResponse)
async def get_profile(user_id: str) -> ProfileResponse:
    """
    Return user profile from ProfileManager (Phase 5).
    Reads from profiles.sqlite managed by ProfileManager.
    Falls back to legacy profiles_db path if available, then returns empty shell.
    """
    from datetime import datetime, timezone

    # Phase 5: use ProfileManager as primary source
    try:
        from nima_core.cognition.profile_manager import ProfileManager

        pm = ProfileManager()
        profile = pm.load(user_id)
        return ProfileResponse(
            user_id=profile.user_id,
            facts=profile.facts,
            preferences=profile.preferences,
            relationship_graph=profile.relationship_graph,
            version=profile.version,
            updated_at=profile.updated_at,
        )
    except (ImportError, AttributeError, KeyError, RuntimeError, ValueError) as exc:
        logger.warning("profile: ProfileManager failed: %s", exc)

    # Legacy fallback: raw profiles.sqlite query
    profiles_db = NIMA_HOME / "memory" / "profiles.sqlite"
    if profiles_db.exists():
        try:
            profile_data = _load_profile_from_db(str(profiles_db), user_id)
            if profile_data:
                return ProfileResponse(**profile_data)
        except (OSError, sqlite3.Error, ValueError, json.JSONDecodeError) as exc:
            logger.warning("profile: DB read failed: %s", exc)

    return ProfileResponse(
        user_id=user_id,
        facts=[],
        preferences={},
        relationship_graph={},
        version=0,
        updated_at=datetime.now(timezone.utc).isoformat(),
    )


# ── Health endpoint ────────────────────────────────────────────────────────────


@app.get("/health")
async def health() -> Dict[str, Any]:
    """Liveness check with storage status."""
    from nima_core.storage.unified_db import HAS_GRAPHQLITE

    unified_ok = NIMA_DB_PATH.exists()

    return {
        "ok": True,
        "version": "3.2.0",
        "storage": {
            "unified_db": str(NIMA_DB_PATH),
            "unified_exists": unified_ok,
            "graphqlite_available": HAS_GRAPHQLITE,
        },
    }


# ═══════════════════════════════════════════════════════════════════════════════
# AFFECTIVE CORE: Next-Generation API Endpoints
# ═══════════════════════════════════════════════════════════════════════════════


class AffectiveRetrieveRequest(BaseModel):
    target_affect: List[float]
    top_k: int = 10
    valence_filter: Optional[str] = None


class AffectiveRetrieveResponse(BaseModel):
    memories: List[Dict[str, Any]]
    count: int
    target_affect: str


@app.post("/retrieve/affective", response_model=AffectiveRetrieveResponse)
async def retrieve_affective(
    req: AffectiveRetrieveRequest,
) -> AffectiveRetrieveResponse:
    conn = None
    try:
        from nima_core.storage.unified_db import (
            retrieve_affectively_resonant_memories,
            get_unified_conn,
        )

        conn = get_unified_conn()
        memories = retrieve_affectively_resonant_memories(
            conn=conn,
            target_affect=req.target_affect,
            top_k=req.top_k,
            valence_filter=req.valence_filter,
        )

        affects_order = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
        dominant_idx = int(max(range(7), key=lambda i: req.target_affect[i]))
        dominant = (
            f"{affects_order[dominant_idx]}({req.target_affect[dominant_idx]:.2f})"
        )

        return AffectiveRetrieveResponse(
            memories=memories,
            count=len(memories),
            target_affect=dominant,
        )
    except (ImportError, RuntimeError, TypeError, ValueError) as exc:
        logger.error("retrieve_affective: %s", exc, exc_info=True)
        return AffectiveRetrieveResponse(memories=[], count=0, target_affect="error")
    finally:
        if conn:
            try:
                conn.close()
            except (AttributeError, OSError, sqlite3.Error):
                pass


class EntityAffectRequest(BaseModel):
    entity_id: int


class EntityAffectResponse(BaseModel):
    entity_id: int
    affect_signature: Optional[List[float]]
    total_interactions: int
    positive_ratio: float


@app.get("/entity/{entity_id}/affect", response_model=EntityAffectResponse)
async def get_entity_affect(entity_id: int) -> EntityAffectResponse:
    try:
        from nima_core.storage.unified_db import (
            get_entity_affective_profile,
            get_unified_conn,
        )

        conn = get_unified_conn()
        profile = get_entity_affective_profile(conn, entity_id)

        if not profile:
            return EntityAffectResponse(
                entity_id=entity_id,
                affect_signature=None,
                total_interactions=0,
                positive_ratio=0.5,
            )

        return EntityAffectResponse(
            entity_id=entity_id,
            affect_signature=profile["affect_signature"],
            total_interactions=profile["total_interactions"],
            positive_ratio=profile["positive_ratio"],
        )
    except (ImportError, KeyError, RuntimeError, TypeError, ValueError) as exc:
        logger.error("get_entity_affect: %s", exc)
        return EntityAffectResponse(
            entity_id=entity_id,
            affect_signature=None,
            total_interactions=0,
            positive_ratio=0.5,
        )


class RecordPatternRequest(BaseModel):
    user_affect_sig: str  # e.g., "SEEKING-0.8"
    response_affect_sig: str  # e.g., "CARE-0.6"
    context_topic: str
    outcome: str  # "positive", "negative", "neutral"
    engagement_score: float = 0.5


class RecordPatternResponse(BaseModel):
    ok: bool
    pattern_key: str


@app.post("/affect/pattern", response_model=RecordPatternResponse)
async def record_response_pattern(req: RecordPatternRequest) -> RecordPatternResponse:
    try:
        from nima_core.storage.unified_db import (
            record_response_pattern,
            get_unified_conn,
        )

        conn = get_unified_conn()
        record_response_pattern(
            conn=conn,
            user_affect_sig=req.user_affect_sig,
            response_affect_sig=req.response_affect_sig,
            context_topic=req.context_topic,
            outcome=req.outcome,
            engagement_score=req.engagement_score,
        )

        pattern_key = (
            f"{req.user_affect_sig}-to-{req.response_affect_sig}-{req.context_topic}"
        )

        return RecordPatternResponse(ok=True, pattern_key=pattern_key)
    except (ImportError, KeyError, RuntimeError, TypeError, ValueError) as exc:
        logger.error("record_response_pattern: %s", exc)
        return RecordPatternResponse(ok=False, pattern_key="error")


class OptimalResponseRequest(BaseModel):
    user_affect_sig: str
    context_topic: str


class OptimalResponseResponse(BaseModel):
    suggested_affect_sig: Optional[str]
    success_rate: float
    occurrence_count: int


@app.post("/affect/optimal", response_model=OptimalResponseResponse)
async def get_optimal_response(req: OptimalResponseRequest) -> OptimalResponseResponse:
    try:
        from nima_core.storage.unified_db import (
            get_optimal_response_pattern,
            get_unified_conn,
        )

        conn = get_unified_conn()
        pattern = get_optimal_response_pattern(
            conn=conn,
            user_affect_sig=req.user_affect_sig,
            context_topic=req.context_topic,
        )

        if not pattern:
            return OptimalResponseResponse(
                suggested_affect_sig=None,
                success_rate=0.0,
                occurrence_count=0,
            )

        return OptimalResponseResponse(
            suggested_affect_sig=pattern["response_affect_sig"],
            success_rate=pattern["success_rate"],
            occurrence_count=pattern["occurrence_count"],
        )
    except (ImportError, KeyError, RuntimeError, TypeError, ValueError) as exc:
        logger.error("get_optimal_response: %s", exc)
        return OptimalResponseResponse(
            suggested_affect_sig=None,
            success_rate=0.0,
            occurrence_count=0,
        )


# ═══════════════════════════════════════════════════════════════════════════════
# FEDERATION: Affective State Broadcasting (Step 5)
# ═══════════════════════════════════════════════════════════════════════════════


class AffectBroadcastRequest(BaseModel):
    gateway_id: str
    affect_vector: List[float]
    timestamp: int


class AffectBroadcastResponse(BaseModel):
    ok: bool


@app.post("/affect/broadcast", response_model=AffectBroadcastResponse)
async def receive_affect_broadcast(
    req: AffectBroadcastRequest,
) -> AffectBroadcastResponse:
    try:
        from nima_core.federation.client import FederationAffectiveState

        if not hasattr(app.state, "federation_affect"):
            from nima_core.federation.registry import get_gateway_id_from_env

            app.state.federation_affect = FederationAffectiveState(
                gateway_id=get_gateway_id_from_env()
            )

        app.state.federation_affect.receive_affect_broadcast(
            req.gateway_id, req.affect_vector
        )

        return AffectBroadcastResponse(ok=True)
    except (ImportError, RuntimeError, TypeError, ValueError) as exc:
        logger.error("receive_affect_broadcast: %s", exc)
        return AffectBroadcastResponse(ok=False)


@app.get("/affect/network")
async def get_network_emotional_state() -> Dict[str, Any]:
    """Get collective emotional state of the federation network."""
    try:
        if hasattr(app.state, "federation_affect"):
            return app.state.federation_affect.get_network_emotional_summary()
        return {"error": "Federation affect not initialized"}
    except (KeyError, RuntimeError, ValueError) as exc:
        logger.error("get_network_emotional_state: %s", exc)
        return {"error": str(exc)}


# ── Internal helpers ───────────────────────────────────────────────────────────


def _to_memory_result(r: Dict[str, Any]) -> MemoryResult:
    """Convert ladybug_recall result dict to MemoryResult schema."""
    return MemoryResult(
        turn_id=str(r.get("turn_id", "")),
        timestamp=int(r.get("timestamp", 0)),
        who=str(r.get("who", "unknown")),
        layer=str(r.get("layer", "episodic")),
        summary=str(r.get("summary", ""))[:300],
        text=str(r.get("text", ""))[:1000],
        score=float(r.get("score", 0.0)),
        strength=float(r.get("strength", 1.0)),
        is_ghost=bool(r.get("is_ghost", False)),
    )


def _build_type_filter(types: List[str]) -> set:
    """Map NIMA 2.0 type names to storage layer names."""
    type_to_layer = {
        "episodic": {"input", "output", "episodic"},
        "semantic": {"semantic", "contemplation"},
        "procedural": {"procedural"},
        "profile": {"profile"},
        "case": {"case"},
        "skill": {"skill", "procedural"},
        "synthesis": {"synthesis"},
    }
    allowed_layers: set = set()
    for t in types:
        allowed_layers.update(type_to_layer.get(t, {t}))
    return allowed_layers


def _matches_type(result: Dict[str, Any], allowed_layers: set) -> bool:
    """Check if a memory result matches the allowed type filter."""
    if not allowed_layers:
        return True
    layer = result.get("layer", "")
    return layer in allowed_layers


def _filter_by_tool_name(
    results: List[Dict[str, Any]], tool_name: str
) -> List[Dict[str, Any]]:
    """
    Phase 3: Keep only memories that have a tool_call_memories row for tool_name.
    Performs a single query against the graph DB to get matching memory IDs,
    then filters the result list. Non-fatal if the table doesn't exist yet.
    """
    import sqlite3

    try:
        graph_db = str(NIMA_DB_PATH)
        conn = sqlite3.connect(graph_db, timeout=3.0)
        try:
            rows = conn.execute(
                "SELECT DISTINCT memory_id FROM tool_call_memories WHERE tool_name = ?",
                (tool_name,),
            ).fetchall()
        finally:
            conn.close()

        if not rows:
            return []
        matched_ids = {row[0] for row in rows}
        # Attempt to match on turn_id or numeric id embedded in results
        filtered = []
        for r in results:
            rid = r.get("id") or r.get("memory_id")
            if rid is not None and int(rid) in matched_ids:
                filtered.append(r)
        return filtered
    except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error) as exc:
        logger.debug("_filter_by_tool_name: %s", exc)
        return results  # Degrade gracefully


async def _store_turn(req: MemorizeRequest) -> bool:
    """
    Write conversation turn to graph.sqlite.
    Extracts input/output from messages, packages tool calls,
    then calls the existing Python storage layer.
    """
    import sqlite3
    import secrets

    # Extract last user→assistant exchange
    input_text = ""
    input_who = req.userId or "user"
    output_text = ""

    user_msgs = [m for m in req.messages if m.role == "user"]
    assistant_msgs = [m for m in req.messages if m.role == "assistant"]

    if user_msgs:
        last_user = user_msgs[-1]
        input_text = last_user.content[:3000]
        input_who = last_user.who or req.userId or "user"

    if assistant_msgs:
        output_text = assistant_msgs[-1].content[:3000]

    # Skip empty turns
    if not input_text and not output_text:
        return False

    graph_db = str(NIMA_DB_PATH)
    turn_id = f"api_{int(time.time() * 1000)}_{secrets.token_hex(4)}"
    timestamp = int(time.time() * 1000)
    session_key = req.sessionKey or "nima-plugin"
    conversation_id = req.conversationId or ""

    summary_input = input_text[:80]
    summary_output = output_text[:100]
    workspace_path = req.workspacePath or ""

    try:
        conn = sqlite3.connect(graph_db, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("BEGIN TRANSACTION")

        cur = conn.execute(
            """INSERT INTO memory_nodes
               (timestamp, layer, text, summary, who, affect_json, session_key,
                conversation_id, turn_id, fe_score, workspace_path)
               VALUES (?, 'input', ?, ?, ?, '{}', ?, ?, ?, 0.6, ?)""",
            (
                timestamp,
                input_text,
                summary_input,
                input_who,
                session_key,
                conversation_id,
                turn_id,
                workspace_path,
            ),
        )
        if cur.lastrowid is None:
            conn.rollback()
            conn.close()
            logger.error("_store_turn: failed to obtain input row id")
            return False
        input_id = int(cur.lastrowid)

        cur = conn.execute(
            """INSERT INTO memory_nodes
               (timestamp, layer, text, summary, who, affect_json, session_key,
                conversation_id, turn_id, fe_score, workspace_path)
               VALUES (?, 'output', ?, ?, 'self', '{}', ?, ?, ?, 0.6, ?)""",
            (
                timestamp,
                output_text,
                summary_output,
                session_key,
                conversation_id,
                turn_id,
                workspace_path,
            ),
        )
        if cur.lastrowid is None:
            conn.rollback()
            conn.close()
            logger.error("_store_turn: failed to obtain output row id")
            return False
        output_id = int(cur.lastrowid)

        conn.execute(
            "INSERT INTO memory_edges (source_id, target_id, relation, weight) VALUES (?, ?, 'responded_to', 1.0)",
            (output_id, input_id),
        )

        conn.execute(
            """INSERT INTO memory_turns
               (turn_id, input_node_id, output_node_id, timestamp, affect_json)
               VALUES (?, ?, ?, ?, '{}')""",
            (turn_id, input_id, output_id, timestamp),
        )

        # Store tool calls if present
        if req.toolCalls:
            _maybe_store_tool_calls(conn, input_id, req.toolCalls)

        conn.commit()
        conn.close()
        logger.debug(
            "_store_turn: committed turn_id=%s input_id=%d output_id=%d",
            turn_id,
            input_id,
            output_id,
        )

        # Phase 4: async MemCell extraction — fire-and-forget
        asyncio.create_task(_extract_and_persist(input_id, input_text))

        # Phase 5: async profile update — fire-and-forget
        asyncio.create_task(
            _update_profile(req.messages, req.userId, [input_id, output_id])
        )

        # Affective Core: Tag memories with detected emotion
        try:
            _tag_memories_with_affect(input_id, output_id, input_text, output_text)
        except (RuntimeError, TypeError, ValueError, sqlite3.Error) as exc:
            logger.debug("_store_turn: affect tagging failed (non-fatal): %s", exc)

        return True

    except sqlite3.OperationalError as exc:
        logger.error("_store_turn: SQLite error: %s", exc)
        return False


def _maybe_store_tool_calls(
    conn: Any, memory_id: int, tool_calls: List[ToolCallItem]
) -> None:
    """
    Persist tool calls to tool_call_memories table if it exists.
    The table is created by NIMA 2.0 Phase 3 migration.
    Non-fatal if table doesn't exist yet.
    """

    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='tool_call_memories'"
        ).fetchall()
    }
    if "tool_call_memories" not in tables:
        return

    ts = int(time.time() * 1000)
    for tc in tool_calls:
        try:
            conn.execute(
                """INSERT INTO tool_call_memories
                   (memory_id, tool_name, tool_params, tool_result, success, timestamp)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    memory_id,
                    tc.tool[:200],
                    json.dumps(tc.params) if tc.params else None,
                    str(tc.result)[:1000] if tc.result is not None else None,
                    1 if tc.success else 0,
                    tc.timestamp or ts,
                ),
            )
        except (sqlite3.Error, TypeError, ValueError) as exc:
            logger.debug("_maybe_store_tool_calls: %s", exc)


async def _store_with_boundary(req: "MemorizeRequest") -> bool:
    """
    Phase 8: Boundary-aware storage.

    Checks whether the conversation segment is complete before storing.
    Buffers messages mid-topic; flushes when boundary is detected.
    """
    try:
        from nima_core.cognition.boundary_detector import BoundaryDetector

        detector = BoundaryDetector()
        msgs_dicts = [{"role": m.role, "content": m.content} for m in req.messages]
        result = detector.check(
            conversation_id=req.conversationId or "",
            messages=msgs_dicts,
            force_flush=req.sessionEnded,
        )

        logger.debug(
            "_store_with_boundary: conv=%s trigger=%s should_flush=%s msgs=%d",
            req.conversationId,
            result.trigger,
            result.should_flush,
            result.message_count,
        )

        if result.should_flush:
            # Use the flushed buffer messages instead of the raw request messages
            if result.buffer_messages:
                flushed_req = MemorizeRequest(
                    messages=[
                        MessageItem(
                            role=m.get("role", "user"), content=m.get("content", "")
                        )
                        for m in result.buffer_messages
                    ],
                    toolCalls=req.toolCalls,
                    userId=req.userId,
                    sessionKey=req.sessionKey,
                    conversationId=req.conversationId,
                    workspacePath=req.workspacePath,
                )
                return await _store_turn(flushed_req)
        return False  # Not yet time to store; buffered

    except (ImportError, AttributeError, RuntimeError, TypeError, ValueError) as exc:
        logger.warning(
            "_store_with_boundary: error, falling back to direct store: %s", exc
        )
        return await _store_turn(req)


def _rerank_results(
    query: str,
    results: List[Dict[str, Any]],
    top_k: int,
) -> List[Dict[str, Any]]:
    """
    Phase 7: Rerank retrieval results using cross-encoder.

    Takes top-20 from results, scores with DeepInfra Qwen3-Reranker-4B,
    returns top_k reranked. Falls back to original order on any error.
    """
    try:
        from nima_core.cognition.reranker import CrossEncoderReranker

        reranker = CrossEncoderReranker()
        if not reranker.is_available():
            return results[:top_k]

        # Build candidates and text map for up to 20 items
        candidates_pool = results[:20]
        candidates: List[tuple] = []
        memory_texts: Dict[int, str] = {}

        for i, r in enumerate(candidates_pool):
            # Use index as pseudo-ID if no real ID is present
            mem_id = r.get("id") or r.get("memory_id") or i
            candidates.append((mem_id, float(r.get("score", 0.0))))
            memory_texts[mem_id] = r.get("text", r.get("summary", ""))

        reranked = reranker.rerank(
            query=query,
            candidates=candidates,
            memory_texts=memory_texts,
            top_k=top_k,
        )

        # Rebuild ordered result list from reranked IDs
        id_to_result = {}
        for i, r in enumerate(candidates_pool):
            mem_id = r.get("id") or r.get("memory_id") or i
            id_to_result[mem_id] = r

        ordered = []
        for mem_id, score in reranked:
            result = id_to_result.get(mem_id)
            if result:
                result = dict(result)
                result["score"] = score  # Replace with reranker score
                ordered.append(result)

        return ordered

    except (ImportError, LookupError, RuntimeError, TypeError, ValueError) as exc:
        logger.warning("[retrieve] reranking failed, falling back to RRF: %s", exc)
        return results[:top_k]


async def _update_profile(
    messages: List[Any], user_id: Optional[str], memory_ids: List[int]
) -> None:
    """Phase 5: Update user profile from conversation — fire-and-forget."""
    if not user_id:
        return
    try:
        from nima_core.cognition.profile_manager import ProfileManager

        pm = ProfileManager()
        msgs = [{"role": m.role, "content": m.content} for m in messages]
        updated = await pm.maybe_update(msgs, user_id=user_id, memory_ids=memory_ids)
        if updated:
            logger.debug("_update_profile: profile updated for user=%s", user_id)
    except (ImportError, KeyError, RuntimeError, TypeError, ValueError) as exc:
        logger.debug("_update_profile: non-fatal error: %s", exc)


async def _extract_and_persist(memory_id: int, text: str) -> None:
    """
    Phase 4: Extract MemCell for a stored memory and persist structured fields back.
    Called as a fire-and-forget background task from _store_turn.
    """
    try:
        from nima_core.cognition.memory_kernel_extractor import MemoryKernelExtractor

        extractor = MemoryKernelExtractor()
        cell = await extractor.extract(text)
        extractor.persist_to_db(memory_id, cell)
        edges = extractor.create_graph_edges_from_cell(memory_id, cell)
        logger.debug(
            "_extract_and_persist: id=%d type=%s importance=%.2f edges=%d method=%s",
            memory_id,
            cell.memory_type,
            cell.importance_hint,
            edges,
            cell.extraction_method,
        )
    except (ImportError, RuntimeError, TypeError, ValueError) as exc:
        logger.debug("_extract_and_persist: non-fatal error: %s", exc)


def _tag_memories_with_affect(
    input_id: int, output_id: int, input_text: str, output_text: str
) -> None:
    from nima_core.cognition.emotion_detection import detect_affect_from_text
    from nima_core.storage.unified_db import (
        get_unified_conn,
        store_memory_affective_tag,
    )

    conn = None
    try:
        conn = get_unified_conn()

        user_affects = detect_affect_from_text(input_text)
        agent_affects = detect_affect_from_text(output_text)

        user_vec = _affects_to_vector(user_affects)
        agent_vec = _affects_to_vector(agent_affects)

        store_memory_affective_tag(conn, input_id, user_vec)
        store_memory_affective_tag(conn, output_id, agent_vec)
        conn.commit()

        logger.debug(
            "_tag_memories_with_affect: input=%d output=%d", input_id, output_id
        )
    except (ImportError, RuntimeError, TypeError, ValueError, sqlite3.Error) as exc:
        logger.debug("_tag_memories_with_affect: non-fatal error: %s", exc)
    finally:
        if conn:
            try:
                conn.close()
            except (OSError, sqlite3.Error, AttributeError):
                pass


def _affects_to_vector(affects: dict) -> list:
    affects_order = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
    return [float(affects.get(affect, 0.0)) for affect in affects_order]


def _load_profile_from_db(db_path: str, user_id: str) -> Optional[Dict[str, Any]]:
    """Load profile from profiles.sqlite if present."""
    import sqlite3

    conn = sqlite3.connect(db_path, timeout=3.0)
    try:
        row = conn.execute(
            "SELECT profile_json, version, updated_at FROM user_profiles WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if not row:
            return None
        profile_data = json.loads(row[0])
        profile_data["version"] = row[1]
        profile_data["updated_at"] = row[2]
        profile_data["user_id"] = user_id
        return profile_data
    finally:
        conn.close()


# ── Entrypoint ─────────────────────────────────────────────────────────────────


def main() -> None:
    port = int(os.environ.get("NIMA_API_PORT", "8766"))
    host = os.environ.get("NIMA_API_HOST", "127.0.0.1")
    logger.info("NIMA API starting on %s:%d", host, port)
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
