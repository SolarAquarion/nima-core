#!/usr/bin/env python3
"""
NIMA 2.0 — Local FastAPI Server
================================
Thin HTTP wrapper around NIMA's existing query and capture logic.
Runs on port 8766. Called exclusively by the OpenClaw plugin.

Endpoints:
  POST /retrieve          — query memories (hebbian_rrf default)
  POST /memorize          — persist conversation turn to SQLite
  GET  /profile/{user_id} — return structured user profile (or best-effort from graph)
  GET  /health            — liveness check

Author: Stella <stella@nova.ai>
Co-Authored-By: Nova <nova@nova.ai>
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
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

_recall_hook_dir = Path.home() / ".openclaw" / "workspace" / "nima-core" / "openclaw_hooks" / "nima-recall-live"
if str(_recall_hook_dir) not in sys.path:
    sys.path.insert(0, str(_recall_hook_dir))

from nima_core.config import (  # noqa: E402
    NIMA_API_HOST,
    NIMA_API_PORT,
    NIMA_DB_PATH,
    NIMA_HOME,
    NIMA_LOG_LEVEL,
)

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
    version="2.0.0",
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
    tool_name: Optional[str] = None  # Phase 3: filter by tool name from tool_call_memories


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
    sessionEnded: bool = False        # Phase 8: force flush on session end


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
    Query NIMA memory using existing recall logic.
    Wraps the existing hybrid_search (vector + FTS5 + Hebbian) layer.
    """
    t0 = time.monotonic()

    try:
        from nima_core.cognition.rrf_retriever import RRFRetriever

        retriever = RRFRetriever(graph_db=NIMA_DB_PATH, fts_db=NIMA_DB_PATH)
        raw_tuples = retriever.retrieve(
            req.query,
            top_k=req.topK,
        )
        raw_results = _hydrate_retrieve_results(raw_tuples, str(NIMA_DB_PATH))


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

        logger.info("retrieve: query=%r topK=%d found=%d method=%s elapsed=%.1fms",
                    req.query[:50], req.topK, len(memories), req.method, elapsed)

        # Phase 5: inject profile summary if userId is provided
        profile_summary: Optional[str] = None
        if req.userId:
            try:
                from nima_core.cognition.profile_manager import ProfileManager
                profile_summary = ProfileManager().get_summary(req.userId, max_facts=5)
            except Exception:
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
        logger.error("retrieve: recall import failed: %s", exc)
        raise HTTPException(status_code=503, detail=f"Memory backend unavailable: {exc}")
    except Exception as exc:
        logger.error("retrieve: unexpected error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc))


# ── Memorize endpoint ──────────────────────────────────────────────────────────

@app.post("/memorize", response_model=MemorizeResponse)
async def memorize(req: MemorizeRequest) -> MemorizeResponse:
    """
    Persist a conversation turn to graph.sqlite.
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

        logger.info("memorize: msgs=%d toolCalls=%d stored=%s elapsed=%.1fms",
                    len(req.messages), len(req.toolCalls), stored, elapsed)

        return MemorizeResponse(
            ok=True,
            stored=stored,
            message="Stored" if stored else "Skipped (filtered)",
            elapsed_ms=round(elapsed, 2),
        )

    except Exception as exc:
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
    except Exception as exc:
        logger.warning("profile: ProfileManager failed: %s", exc)

    # Legacy fallback: raw profiles.sqlite query
    profiles_db = NIMA_HOME / "memory" / "profiles.sqlite"
    if profiles_db.exists():
        try:
            profile_data = _load_profile_from_db(str(profiles_db), user_id)
            if profile_data:
                return ProfileResponse(**profile_data)
        except Exception as exc:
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
    graph_ok = NIMA_DB_PATH.exists()

    return {
        "ok": True,
        "version": "2.0.0",
        "storage": {
            "graph_sqlite": str(NIMA_DB_PATH),
            "graph_exists": graph_ok,
        },
    }



def _hydrate_retrieve_results(
    raw_tuples: List[tuple],
    db_path: str,
    top_k: int = 0,
) -> List[Dict[str, Any]]:
    """Convert List[Tuple[int,float]] → List[Dict] for downstream consumers.

    Preserves RRF ranking order by iterating raw_tuples sequence
    rather than relying on SQL IN(...) order.
    """
    if not raw_tuples:
        return []

    ids = [mid for mid, _ in raw_tuples]
    score_map = {mid: s for mid, s in raw_tuples}
    import sqlite3
    conn = None
    try:
        conn = sqlite3.connect(db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        # Build placeholders for parameterized query
        placeholders = ",".join("?" * len(ids))
        # Preserve ranking by ordering with CASE WHEN
        case_order = "CASE id " + " ".join(f"WHEN {mid} THEN {idx}" for idx, mid in enumerate(ids)) + f" ELSE {len(ids)} END"
        sql = (
            "SELECT id,text,summary,who,layer,timestamp,turn_id,strength,is_ghost "
            "FROM memory_nodes "
            "WHERE id IN (" + placeholders + ") "
            "ORDER BY " + case_order
        )
        rows = conn.execute(sql, ids).fetchall()

        # Build lookup map and re-order by raw_tuples sequence
        row_map: Dict[int, sqlite3.Row] = {row["id"]: row for row in rows}
        results: List[Dict[str, Any]] = []
        for mid, _score in raw_tuples:
            if mid not in row_map:
                continue  # memory deleted or pruned — skip
            row = row_map[mid]
            results.append({
                "id": mid,
                "turn_id": row["turn_id"] or "",
                "timestamp": row["timestamp"] or 0,
                "who": row["who"] or "unknown",
                "layer": row["layer"] or "episodic",
                "summary": row["summary"] or "",
                "text": row["text"] or "",
                "score": score_map.get(mid, 0.0),
                "strength": row["strength"] if row["strength"] is not None else 1.0,
                "is_ghost": bool(row["is_ghost"]) if row["is_ghost"] is not None else False,
            })
        return results
    except sqlite3.Error as exc:
        logger.exception(
            "_hydrate_retrieve_results: DB lookup failed",
            extra={"db_path": db_path, "ids": ids},
        )
        raise
    finally:
        if conn:
            conn.close()


def _to_memory_result(r: Dict[str, Any]) -> MemoryResult:
    """Convert recall result dict to MemoryResult schema."""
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
    except Exception as exc:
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

    try:
        conn = sqlite3.connect(graph_db, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("BEGIN TRANSACTION")

        cur = conn.execute(
            """INSERT INTO memory_nodes
               (timestamp, layer, text, summary, who, affect_json, session_key,
                conversation_id, turn_id, fe_score)
               VALUES (?, 'input', ?, ?, ?, '{}', ?, ?, ?, 0.6)""",
            (timestamp, input_text, summary_input, input_who,
             session_key, conversation_id, turn_id),
        )
        input_id = cur.lastrowid

        cur = conn.execute(
            """INSERT INTO memory_nodes
               (timestamp, layer, text, summary, who, affect_json, session_key,
                conversation_id, turn_id, fe_score)
               VALUES (?, 'output', ?, ?, 'self', '{}', ?, ?, ?, 0.6)""",
            (timestamp, output_text, summary_output,
             session_key, conversation_id, turn_id),
        )
        output_id = cur.lastrowid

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
        logger.debug("_store_turn: committed turn_id=%s input_id=%d output_id=%d",
                     turn_id, input_id, output_id)

        # Phase 4: async MemCell extraction — fire-and-forget
        asyncio.create_task(_extract_and_persist(input_id, input_text))

        # Phase 5: async profile update — fire-and-forget
        asyncio.create_task(
            _update_profile(req.messages, req.userId, [input_id, output_id])
        )

        return True

    except sqlite3.OperationalError as exc:
        logger.error("_store_turn: SQLite error: %s", exc)
        return False


def _maybe_store_tool_calls(conn: Any, memory_id: int, tool_calls: List[ToolCallItem]) -> None:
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
        except Exception as exc:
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
            conversation_id=req.conversationId,
            messages=msgs_dicts,
            force_flush=req.sessionEnded,
        )

        logger.debug(
            "_store_with_boundary: conv=%s trigger=%s should_flush=%s msgs=%d",
            req.conversationId, result.trigger, result.should_flush, result.message_count,
        )

        if result.should_flush:
            # Use the flushed buffer messages instead of the raw request messages
            if result.buffer_messages:
                flushed_req = MemorizeRequest(
                    messages=[MessageItem(role=m.get("role", "user"), content=m.get("content", "")) for m in result.buffer_messages],
                    toolCalls=req.toolCalls,
                    userId=req.userId,
                    sessionKey=req.sessionKey,
                    conversationId=req.conversationId,
                )
                return await _store_turn(flushed_req)
        return False  # Not yet time to store; buffered

    except Exception as exc:
        logger.warning("_store_with_boundary: error, falling back to direct store: %s", exc)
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

    except Exception as exc:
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
    except Exception as exc:
        logger.debug("_update_profile: non-fatal error: %s", exc)


async def _extract_and_persist(memory_id: int, text: str) -> None:
    """
    Phase 4: Extract MemCell for a stored memory and persist structured fields back.
    Called as a fire-and-forget background task from _store_turn.
    """
    try:
        from nima_core.cognition.memcell_extractor import MemCellExtractor

        extractor = MemCellExtractor()
        cell = await extractor.extract(text)
        extractor.persist_to_db(memory_id, cell)
        edges = extractor.create_graph_edges_from_cell(memory_id, cell)
        logger.debug(
            "_extract_and_persist: id=%d type=%s importance=%.2f edges=%d method=%s",
            memory_id, cell.memory_type, cell.importance_hint, edges, cell.extraction_method,
        )
    except Exception as exc:
        logger.debug("_extract_and_persist: non-fatal error: %s", exc)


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
    port = NIMA_API_PORT
    host = NIMA_API_HOST
    logger.info("NIMA API starting on %s:%d", host, port)
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
