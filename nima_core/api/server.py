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
import struct

from nima_core.cognition.memory_kernel_extractor import classify_lobe, infer_memory_type, classify_cortex

import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import sqlite3
import uvicorn
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

# ── Path bootstrap ─────────────────────────────────────────────────────────────
# Allow importing nima_core modules without install
_repo_root = Path(__file__).parent.parent.parent
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))

from nima_core.config import (  # noqa: E402
    NER_ENABLED,
    NIMA_AFFECT_MODEL,
    NIMA_API_HOST,
    NIMA_API_PORT,
    NIMA_DB_PATH,
    NIMA_HOME,
    NIMA_LOG_LEVEL,
    NIMA_OLLAMA_BASE_URL,
)
from nima_core.storage.graph_repository import GraphRepository as _GraphRepository  # noqa: E402

# ── RRFRetriever instance cache (avoids per-request reinitalization) ──────
_retriever: "RRFRetriever | None" = None  # noqa: F821
_retriever_lock = asyncio.Lock()


async def _get_retriever() -> "RRFRetriever":  # noqa: F821
    """Lazily initialize and cache the shared RRFRetriever instance."""
    global _retriever
    if _retriever is not None:
        return _retriever
    async with _retriever_lock:
        # Double-check after acquiring lock
        if _retriever is not None:
            return _retriever
        logger.info("Warming up RRFRetriever (first /retrieve call)...")
        from nima_core.cognition.rrf_retriever import RRFRetriever
        _retriever = RRFRetriever(graph_db=NIMA_DB_PATH, fts_db=NIMA_DB_PATH)
        logger.info("RRFRetriever ready")
        return _retriever


# ── Background task registry (prevents GC of fire-and-forget Task objects) ─────
_background_tasks: set = set()


def _track_task(coro) -> asyncio.Task:
    """Schedule a fire-and-forget coroutine and track its Task reference."""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(lambda t: _background_tasks.discard(t))
    return task


# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=getattr(logging, NIMA_LOG_LEVEL, logging.INFO),
    format="%(asctime)s [nima-api] %(levelname)s %(message)s",
)
logger = logging.getLogger("nima.api")

# ── FastAPI app + lifespan (PR3) ──────────────────────────────────────────────
#
# The lifespan context manager does two things at boot:
#
#  1. Verify that Ollama is reachable and `nomic-embed-text` is pulled.
#     Federation requires every node to use the same embedding model,
#     and the Claude Desktop path requires synchronous embedding at
#     write time. If ollama is missing, we fail loudly at boot rather
#     than silently degrade to empty recall. Opt out via
#     `NIMA_REQUIRE_OLLAMA=0` for CI environments that don't have a
#     model server.
#
#  2. Start the background enrichment worker that drains stuck
#     extraction_status='pending' rows (PR3 change #4, added below).
#     Stopped cleanly on shutdown.

from contextlib import asynccontextmanager  # noqa: E402


@asynccontextmanager
async def _nima_lifespan(app: FastAPI):
    # ── Startup ───────────────────────────────────────────────────────────────

    # DB health monitor: runs PRAGMA quick_check on the unified DB every
    # 5 minutes on a daemon thread so corruption at runtime is visible
    # even if no request touches the health flag. Starts before any
    # other subsystem so a corrupt DB is flagged before the retriever
    # warmup tries to use it.
    from nima_core.config import NIMA_DB_PATH
    from nima_core.storage.db_health import detect_concurrent_writers
    from nima_core.storage.db_health_monitor import DBHealthMonitor

    # Double-writer detector (Task C3). A competing write lock from
    # another process (CLI backfill, stray dev server, etc.) is the
    # most common cause of corruption — surface it loudly at startup
    # so the operator can investigate before damage accumulates.
    if detect_concurrent_writers(NIMA_DB_PATH):
        logger.error(
            "STARTUP: another process holds a write lock on %s — "
            "this is the most common cause of DB corruption. Check for "
            "stray API / CLI / worker processes: lsof %s",
            NIMA_DB_PATH, NIMA_DB_PATH,
        )

    _db_health_monitor = DBHealthMonitor(
        db_path=NIMA_DB_PATH,
        interval_seconds=float(os.environ.get("NIMA_DB_HEALTH_INTERVAL_SEC", "300")),
    )
    _db_health_monitor.start()
    logger.info("NIMA startup: db health monitor started")

    require_ollama = os.environ.get("NIMA_REQUIRE_OLLAMA", "") == "1"
    try:
        from nima_core.embeddings import is_ollama_available, EMBEDDING_MODEL
    except ImportError as exc:
        logger.warning("NIMA startup: nima_core.embeddings import failed: %s — Ollama checks skipped", exc)
        is_ollama_available = lambda: False  # noqa: E731
        EMBEDDING_MODEL = "nomic-embed-text"

    if is_ollama_available():
        logger.info("NIMA startup: ollama + %s available", EMBEDDING_MODEL)
        # Warm up the cached RRFRetriever eagerly (not lazy) so first /retrieve
        # doesn't pay the initialization tax on a user-facing request.
        logger.info("NIMA startup: warming up RRFRetriever...")
        try:
            _r = await _get_retriever()
            # Load embedding cache, pre-start fast-pool workers, and
            # pre-embed a primer so the Ollama HTTP connection is warm
            # before the first real query lands.
            try:
                _r.prewarm()
                logger.info("NIMA startup: RRFRetriever prewarmed")
            except Exception as exc:
                logger.warning("NIMA startup: prewarm failed: %s", exc)
            logger.info("NIMA startup: RRFRetriever ready")
        except Exception as exc:
            logger.warning("NIMA startup: RRFRetriever warmup failed (will init lazily): %s", exc)
    elif require_ollama:
        raise RuntimeError(
            f"NIMA requires Ollama running with `{EMBEDDING_MODEL}`. "
            f"Start Ollama and run `ollama pull {EMBEDDING_MODEL}`. "
            f"Unset NIMA_REQUIRE_OLLAMA to allow degraded startup."
        )
    else:
        logger.warning(
            "NIMA startup: Ollama not available (model: %s) — starting in degraded mode. "
            "Retrieval will fail until Ollama is running. Run `ollama pull %s` to restore.",
            EMBEDDING_MODEL, EMBEDDING_MODEL,
        )

    # Background enrichment worker (PR3 change #4).
    # Drains extraction_status='pending' rows periodically and retries
    # failed LLM extractions so no row stays stuck. See
    # _enrichment_worker_loop below for the scan query and retry policy.
    #
    # The worker now sleeps for one interval BEFORE its first scan so a
    # large backlog can't spike CPU/LLM traffic during startup. Set
    # NIMA_ENRICHMENT_WORKER_ENABLED=0 to skip the worker entirely (e.g.
    # when running short-lived integration tests or a read-only debug
    # instance).
    worker_task: Optional[asyncio.Task] = None
    if _enrichment_worker_enabled():
        worker_task = _track_task(_enrichment_worker_loop())
        logger.info("NIMA startup: enrichment worker started")
    else:
        logger.info(
            "NIMA startup: enrichment worker disabled via "
            "NIMA_ENRICHMENT_WORKER_ENABLED=0"
        )

    # Federation sync daemon (PR4)
    _federation_stop_event: Optional[asyncio.Event] = None
    _federation_task: Optional[asyncio.Task] = None
    if os.environ.get("NIMA_FEDERATION_ROLE") == "leaf":
        from nima_core.federation.sync_daemon import _sync_daemon_loop
        _federation_stop_event = asyncio.Event()
        _federation_task = asyncio.create_task(_sync_daemon_loop(_federation_stop_event))
        logger.info("NIMA startup: federation sync daemon started")

    try:
        yield
    finally:
        # ── Shutdown ──────────────────────────────────────────────────────────
        try:
            _db_health_monitor.stop()
            logger.info("NIMA shutdown: db health monitor stopped")
        except Exception as exc:
            logger.warning("NIMA shutdown: db health monitor stop failed: %s", exc)

        # Clean-shutdown WAL checkpoint (Task C4). On SIGTERM / SIGINT
        # we force a TRUNCATE checkpoint so the WAL file is flushed
        # into the main DB and the next open starts from a clean
        # state. kill -9 bypasses this and can leave WAL inconsistent.
        # Use stdlib sqlite3 (same as _create_nima_conn) here — closing
        # a sqlean+sqlite_vec connection after checkpoint corrupts the
        # WAL for subsequent stdlib sqlite3 readers in tests.
        try:
            _c = _create_nima_conn(timeout=5.0)
            try:
                _c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                _c.close()
            logger.info("NIMA shutdown: WAL checkpoint truncated")
        except Exception as exc:
            logger.error("NIMA shutdown: WAL checkpoint failed: %s", exc)

        if worker_task:
            worker_task.cancel()
            try:
                await worker_task
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.warning(
                    "NIMA shutdown: enrichment worker ended with error: %s",
                    exc,
                )
            logger.info("NIMA shutdown: enrichment worker stopped")

        if _federation_stop_event is not None and _federation_task is not None:
            _federation_stop_event.set()
            try:
                await asyncio.wait_for(_federation_task, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                _federation_task.cancel()
                try:
                    await _federation_task
                except (asyncio.CancelledError, Exception):
                    pass
            logger.info("NIMA shutdown: federation sync daemon stopped")


app = FastAPI(
    title="NIMA Memory API",
    description="Local memory API for NIMA 2.0 OpenClaw plugin",
    version="2.0.0",
    lifespan=_nima_lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:*", "http://127.0.0.1:*"],
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["*"],
)

# Federation hub router — mounted only when this node is acting as a hub (PR4)
if os.environ.get("NIMA_FEDERATION_ROLE") == "hub":
    from nima_core.federation.hub_endpoints import router as federation_router
    app.include_router(federation_router)
    logger.info("NIMA startup: federation hub endpoints mounted at /federation/*")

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
    skipRerank: bool = Field(default=False)  # Phase 8: bypass reranking for latency-sensitive callers
    # Brain-spatial pre-filters (all optional — omit for global search)
    lobe: Optional[str] = None      # Project/person/workspace domain
    region: Optional[str] = None    # Specific topic within lobe
    cortex: Optional[str] = None    # Memory type class (facts/events/discoveries/preferences/advice)
    # Affect-guided retrieval (all optional — omit for affect-neutral search)
    currentAffect: Optional[List[float]] = None  # 7D Panksepp vector from current session
    affectWeight: float = Field(default=0.3, ge=0.0, le=1.0)  # Blend weight for affect resonance boost

import json as _json  # noqa: E402


def _json_changed_fields(old_attrs, new_attrs):
    """Return a JSON array of field names that changed between old and new row JSON."""
    try:
        old = _json.loads(old_attrs) if old_attrs else {}
        new = _json.loads(new_attrs) if new_attrs else {}
    except Exception:
        return "[]"
    changed = sorted(
        key for key in set(old) | set(new)
        if old.get(key) != new.get(key)
    )
    return _json.dumps(changed)


def _create_nima_conn(timeout: float = 5.0) -> sqlite3.Connection:
    """Create a NIMA-flavored SQLite connection with json_changed_fields registered.

    Enables foreign-key enforcement so DELETE on memory_nodes cascades to
    dependent tables (memory_entities, memory_turns, tool_call_memories,
    etc.) instead of silently orphaning rows. SQLite's foreign_keys pragma
    is connection-local, so every new connection must set it explicitly.
    """
    import sqlite3 as _sqlite3
    conn = _sqlite3.connect(str(NIMA_DB_PATH), timeout=timeout)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.create_function("json_changed_fields", 2, _json_changed_fields)
    return conn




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
    workspacePath: Optional[str] = None  # Brain-spatial: used to derive lobe
    boundaryDetection: bool = False  # Phase 8: enable conversation boundary detection
    sessionEnded: bool = False        # Phase 8: force flush on session end


class MemoryResult(BaseModel):
    id: Optional[int] = None   # memory_nodes.id — required for nima_forget
    turn_id: str
    timestamp: int
    who: str
    layer: str
    summary: str
    text: str
    score: float
    # PR2b: normalized score in [0, 1] derived from min-max scaling
    # the reranker output, plus a coarse confidence bucket the
    # model can render as "high|medium|low" without doing its own
    # math. `score` stays as the raw RRF / reranker score for
    # backwards-compatibility; the new `normalized_score` is what
    # confidence is computed from.
    normalized_score: Optional[float] = None
    confidence: Optional[str] = None  # "high" | "medium" | "low"
    strength: float = 1.0
    is_ghost: bool = False


class SearchMetadata(BaseModel):
    """PR2b: per-query telemetry surfaced in /retrieve responses.

    Lets the MCP client (and downstream debugging) understand
    how a recall result was assembled — how many candidates the
    retriever reached in total, how many overlapped across
    signals, where time was spent — so the model can caveat
    answers when the federation status is degraded or the
    intersection is unusually small.

    IMPORTANT (PR #259 review): the `semantic_candidates` and
    `symbolic_candidates` field NAMES are historical but their
    current SEMANTICS are AGGREGATED across every signal
    (vector, keyword, graph, hebbian, response_patterns,
    emotional), not per-signal. The retriever doesn't yet
    attribute per-signal counts — PR2c will add that without
    breaking this contract.
    """
    # Number of UNIQUE memory ids the query reached across every
    # signal — the size of the union before RRF fusion. Despite
    # the "semantic" name this is NOT vector-signal-only.
    semantic_candidates: int = 0
    # TOTAL number of mids the retriever produced across all
    # signals, including duplicates — an id that surfaced in
    # both the vector and keyword signals counts twice here.
    # Despite the "symbolic" name this is NOT keyword-signal-only.
    symbolic_candidates: int = 0
    # Count of unique ids that appeared in ≥2 signals — the
    # strongest fusion winners, where multiple independent
    # signals agreed.
    intersection_size: int = 0
    search_time_ms: float = 0.0   # total /retrieve handler wall-clock
    federation_status: str = "local-only"  # "complete" | "local-only" | "hub-degraded"


class RetrieveResponse(BaseModel):
    memories: List[MemoryResult]
    count: int
    query: str
    method: str
    elapsed_ms: float
    profile_summary: Optional[str] = None  # Phase 5: compressed profile context
    search_metadata: Optional[SearchMetadata] = None  # PR2b


class MemorizeResponse(BaseModel):
    ok: bool
    stored: bool
    message: str
    elapsed_ms: float
    memory_id: Optional[int] = None   # id of the input row, for later nima_forget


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
        retriever = await _get_retriever()
        from nima_core.mcp_server.namespace_resolver import resolve_read_namespaces
        # Over-retrieve 3x for reranker candidate pool
        retrieve_k = max(req.topK * 3, 30) if not req.skipRerank else req.topK

        # PR2a fail-closed namespace resolution. PR2a round-3
        # hardening (coderabbit PR #258 major):
        #
        # - Whitespace-only userId values (`"   "`) are treated as
        #   missing, not as a real tenant identifier. The prior
        #   `req.userId or "lilu"` would treat `"   "` as truthy and
        #   then `resolve_read_namespaces("   ")` returned an empty
        #   set, which later crashed with a 500 instead of returning
        #   a clean 400.
        #
        # - The `'lilu'` default is preserved for the legacy hook
        #   path (OpenClaw plugin posts to /retrieve without a
        #   userId). This is documented as the hook-compat fallback
        #   and exists only because rewriting every hook caller to
        #   pass an explicit userId is out of scope for PR2a. The
        #   fallback is narrow: unknown callers resolve to the
        #   single-tenant 'lilu' namespace, never to a group or the
        #   admin sentinel. A future PR will remove the fallback
        #   once the hook plugin is updated.
        raw_user_id = (req.userId or "").strip()
        caller_user_id = raw_user_id or "lilu"
        namespaces = resolve_read_namespaces(caller_user_id)

        # Brain-spatial pre-filter: resolve candidate ID set before
        # RRF signals fire. PR2a round-2 fix (coderabbit PR #258
        # critical): `get_memory_ids_by_spatial` must receive the
        # authorized namespace set so its WHERE clause intersects
        # with the tenant filter before the IDs land in
        # `_apply_spatial_strategy` as a standalone RRF signal.
        # Without this, a caller supplying an explicit
        # lobe/region/cortex filter would see cross-tenant
        # memories bypass PR2a's per-signal enforcement.
        spatial_ids = None
        if req.lobe or req.region or req.cortex:
            from nima_core.storage.unified_db import get_memory_ids_by_spatial
            spatial_conn = _create_nima_conn(timeout=3.0)
            try:
                spatial_ids = get_memory_ids_by_spatial(
                    spatial_conn,
                    lobe=req.lobe, region=req.region, cortex=req.cortex,
                    namespaces=namespaces,
                )
            finally:
                spatial_conn.close()

        signal_counts: Dict[str, int] = {}
        # Run the synchronous RRF retrieve in a thread pool with an overall
        # 3-second timeout so a single slow signal (e.g. FTS5 BM25 on a large
        # corpus) never blocks the FastAPI event loop indefinitely.
        # Returning 503 triggers the nima-api.js circuit breaker so the
        # client fails fast instead of hammering a degraded server.
        loop = asyncio.get_running_loop()
        try:
            raw_tuples = await asyncio.wait_for(
                loop.run_in_executor(
                    None,  # default executor
                    lambda: retriever.retrieve(
                        req.query,
                        namespaces=namespaces,
                        top_k=retrieve_k,
                        spatial_ids=spatial_ids,
                        signal_counts=signal_counts,
                    ),
                ),
                timeout=3.0,
            )
        except asyncio.TimeoutError:
            logger.warning("[retrieve] retriever.retrieve timed out after 3 s")
            return JSONResponse(status_code=503, content={"error": "NIMA retrieve timed out after 3 s", "ok": False})

        # Resolve (memory_id, score) tuples → full memory dicts.
        # No post-filter here — the namespace constraint was applied
        # in the SQL of every signal inside retriever.retrieve().
        raw_results = _resolve_memory_dicts(raw_tuples, top_k=retrieve_k)
        logger.debug(
            "retrieve: raw_tuples=%d resolved=%d namespaces=%s signals=%s",
            len(raw_tuples), len(raw_results), sorted(namespaces), signal_counts,
        )

        # Optional: filter by memory type (layer) if types specified
        if req.types:
            type_map = _build_type_filter(req.types)
            raw_results = [r for r in raw_results if _matches_type(r, type_map)]

        # Phase 3: optional tool_name filter — keep only memories linked to that tool
        if req.tool_name:
            raw_results = _filter_by_tool_name(raw_results, req.tool_name)

        # Affect-guided boost: if caller provides a 7D session affect vector,
        # query resonant memories and add affectWeight * resonance_score to each result.
        if req.currentAffect and len(req.currentAffect) == 7:
            try:
                from nima_core.storage.unified_db import retrieve_affectively_resonant_memories
                affect_conn = _create_nima_conn(timeout=3.0)
                try:
                    resonant = retrieve_affectively_resonant_memories(affect_conn, req.currentAffect)
                finally:
                    affect_conn.close()
                resonance_map = {r["id"]: r["affect_match_score"] for r in resonant}
                for r in raw_results:
                    rid = r.get("id")
                    if rid in resonance_map:
                        r["score"] = float(r.get("score", 0.0)) + req.affectWeight * resonance_map[rid]
                raw_results.sort(key=lambda r: r.get("score", 0.0), reverse=True)
            except Exception as exc:
                logger.warning("[retrieve] affect boost failed: %s", exc)

        # Phase 7+8: cross-encoder reranking (default on, skip if requested or latency exceeded)
        elapsed_first_stage = (time.monotonic() - t0) * 1000
        if not req.skipRerank and len(raw_results) > 1 and elapsed_first_stage < 500:
            raw_results = _rerank_results(req.query, raw_results, req.topK)

        # PR2b: normalize scores and bucket confidence on the final
        # top_k slice. We do this on the post-rerank ordering so the
        # min/max scaling reflects the actual fused-and-reranked
        # quality of THIS query, not the pre-rerank quality. The
        # normalized score is in [0, 1] and the bucket is
        # high|medium|low per the contract documented on
        # CrossEncoderReranker.confidence_bucket.
        top_slice = raw_results[: req.topK]
        if top_slice:
            from nima_core.cognition.reranker import CrossEncoderReranker
            score_pairs = [(idx, float(r.get("score", 0.0))) for idx, r in enumerate(top_slice)]
            normalized = CrossEncoderReranker.normalize_scores(score_pairs)
            for (orig_idx, norm_score), result_dict in zip(normalized, top_slice):
                result_dict["normalized_score"] = norm_score
                result_dict["confidence"] = CrossEncoderReranker.confidence_bucket(norm_score)

        memories = [_to_memory_result(r) for r in top_slice]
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

        # PR2b: build search_metadata from the real signal counts
        # populated by the retriever (not hardcoded).
        search_metadata = SearchMetadata(
            semantic_candidates=int(signal_counts.get("semantic_candidates", 0)),
            symbolic_candidates=int(signal_counts.get("symbolic_candidates", 0)),
            intersection_size=int(signal_counts.get("intersection_size", 0)),
            search_time_ms=round(elapsed, 2),
            federation_status="local-only",  # PR4 will populate from sync state
        )

        return RetrieveResponse(
            memories=memories,
            count=len(memories),
            query=req.query,
            method=req.method,
            elapsed_ms=round(elapsed, 2),
            profile_summary=profile_summary,
            search_metadata=search_metadata,
        )

    except ImportError as exc:
        logger.error("retrieve: recall import failed: %s", exc)
        raise HTTPException(status_code=503, detail=f"Memory backend unavailable: {exc}")
    except Exception as exc:
        logger.error("retrieve: unexpected error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="retrieve failed") from exc


# ── Memorize endpoint ──────────────────────────────────────────────────────────

@app.post("/memorize", response_model=MemorizeResponse)
async def memorize(req: MemorizeRequest) -> MemorizeResponse:
    """
    Persist a conversation turn to graph.sqlite.
    Reuses the same storage logic as the nima-memory plugin.
    """
    t0 = time.monotonic()

    # PR2b: NAMESPACE_ADMIN_ALL is a reserved sentinel used by the
    # retriever to grant cross-namespace read access for admin-style
    # queries. Refuse to let any real user squat on the label by
    # writing memories tagged with it. The sentinel must remain
    # write-only at the API boundary (only constructed by trusted
    # internal callers).
    from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL
    if req.userId == NAMESPACE_ADMIN_ALL:
        raise HTTPException(
            status_code=400,
            detail=(
                f"userId {NAMESPACE_ADMIN_ALL!r} is a reserved admin "
                "sentinel and cannot be used for memorize"
            ),
        )

    try:
        # Both storage paths return Optional[int]: the input row's id on
        # success, None on skip/buffer/fail. MCP clients need this id
        # so they can call nima_forget(memory_id=..., user_id=...)
        # later, including the boundary-detection flush path.
        if req.boundaryDetection and req.conversationId:
            stored_result = await _store_with_boundary(req)
        else:
            stored_result = await _store_turn(req)

        memory_id: Optional[int] = (
            stored_result if isinstance(stored_result, int) else None
        )
        stored_ok = memory_id is not None

        elapsed = (time.monotonic() - t0) * 1000

        logger.info("memorize: msgs=%d toolCalls=%d stored=%s memory_id=%s elapsed=%.1fms",
                    len(req.messages), len(req.toolCalls), stored_ok, memory_id, elapsed)

        return MemorizeResponse(
            ok=True,
            stored=stored_ok,
            message="Stored" if stored_ok else "Skipped (filtered)",
            elapsed_ms=round(elapsed, 2),
            memory_id=memory_id,
        )

    except Exception as exc:
        logger.error("memorize: error: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail="memorize failed")


# ── Profile endpoint ───────────────────────────────────────────────────────────

@app.get("/profile/{user_id}", response_model=ProfileResponse)
async def get_profile(user_id: str) -> ProfileResponse:
    """
    Return user profile from ProfileManager (Phase 5).
    Reads from profiles.sqlite managed by ProfileManager.
    Falls back to legacy profiles_db path if available, then returns empty shell.
    """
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

    ollama_available = False
    try:
        from nima_core.embeddings import is_ollama_available
        ollama_available = is_ollama_available()
    except Exception:
        pass

    return {
        "ok": True,
        "version": "2.0.0",
        "storage": {
            "graph_sqlite": str(NIMA_DB_PATH),
            "graph_exists": graph_ok,
        },
        "ollama_available": ollama_available,
    }


# ── Precognition endpoints ─────────────────────────────────────────────────────


class PrecognitionsResponse(BaseModel):
    compact: Optional[str] = None
    rich: Optional[str] = None
    precognitions: List[Dict[str, Any]] = Field(default_factory=list)
    count: int = 0
    oldest_prediction_age_sec: Optional[int] = None


class PreparePrecognitionsResponse(BaseModel):
    status: str  # "ok" | "no_signal" | "error"
    precog_count: int = 0
    detail: Optional[str] = None


@app.post("/precognitions/prepare", response_model=PreparePrecognitionsResponse)
async def prepare_precognitions() -> PreparePrecognitionsResponse:
    """Refresh PREP_DIR/latest.json via precog_actions.prepare().

    Non-blocking semantics: callers should fire-and-forget; degrades on failure
    rather than returning 500. Preserves the 4h PREP_TTL freshness contract so
    the compact 🔮 Prep line stays valid between miner-cron runs.
    """
    from nima_core.cognition import precog_actions
    try:
        result = precog_actions.prepare()
        return PreparePrecognitionsResponse(
            status=result.get("status", "ok"),
            precog_count=result.get("active_count", 0),
            detail=result.get("reason"),
        )
    except Exception as exc:
        logger.warning("/precognitions/prepare failed (non-fatal): %s", exc)
        return PreparePrecognitionsResponse(status="error", detail="prepare_failed")


@app.get("/precognitions", response_model=PrecognitionsResponse)
async def get_precognitions(top_k: int = Query(5, ge=1, le=50)) -> PrecognitionsResponse:
    """Return current precognitions in compact + rich + raw form.

    Caller should POST /precognitions/prepare first to ensure compact freshness
    (PREP_TTL is 4h; stale cache returns compact=None).
    """
    from nima_core.cognition.precog_actions import get_active_precognitions, get_prep_context
    from nima_core.precognition.context_generator import ContextGenerator

    try:
        precogs = get_active_precognitions()[:top_k]
    except Exception as exc:
        logger.warning("get_active_precognitions failed: %s", exc)
        precogs = []

    # Normalize fields; handle JSON-string vs list source_predictors (PM4)
    normalized = []
    oldest_age: Optional[int] = None
    now = int(time.time())
    for p in precogs:
        sources = p.get("source_predictors")
        if isinstance(sources, str):
            try:
                sources = json.loads(sources)
            except Exception:
                sources = None
        wp = p.get("when_predicted")
        if isinstance(wp, (int, float)):
            age = now - int(wp)
            if oldest_age is None or age > oldest_age:
                oldest_age = age
        normalized.append({
            "id": p.get("id"),
            "what": p.get("prediction_text") or p.get("what", ""),
            "confidence": float(p.get("confidence", 0.0) or 0.0),
            "who": p.get("participants") or p.get("who"),
            "source_predictors": sources,
        })

    rich_raw = ContextGenerator().generate_context(normalized)
    rich = rich_raw if rich_raw else None  # generate_context returns "" on empty list

    compact = None
    try:
        compact = get_prep_context()
    except Exception as exc:
        logger.debug("get_prep_context failed: %s", exc)

    logger.info(
        "/precognitions served count=%d compact=%s rich=%s",
        len(normalized), bool(compact), bool(rich),
    )
    return PrecognitionsResponse(
        compact=compact,
        rich=rich,
        precognitions=normalized,
        count=len(normalized),
        oldest_prediction_age_sec=oldest_age,
    )


# ── Delete endpoint ────────────────────────────────────────────────────────────

@app.delete("/memory/{memory_id}")
async def delete_memory(memory_id: int, namespace: str) -> Dict[str, Any]:
    """
    Delete a memory by id, enforcing namespace ownership.

    Requires `?namespace=<user_id>` query param. The row is only deleted
    when `memory_nodes.namespace = ?namespace`, preventing a caller in one
    namespace from deleting memories owned by another. Returns 404 when
    the row does not exist in that namespace (same response for "not
    found" and "forbidden" to avoid leaking existence across namespaces).
    """
    if not namespace or not namespace.strip():
        raise HTTPException(status_code=400, detail="namespace query param is required")

    conn = _create_nima_conn(timeout=5.0)
    try:
        cursor = conn.execute(
            "DELETE FROM memory_nodes WHERE id = ? AND namespace = ?",
            (memory_id, namespace),
        )
        conn.commit()

        if cursor.rowcount == 0:
            raise HTTPException(
                status_code=404,
                detail=f"memory {memory_id} not found in namespace {namespace!r}",
            )

        logger.info("delete_memory: id=%d namespace=%r deleted (fk cascade on)", memory_id, namespace)
        return {"ok": True, "memory_id": memory_id, "namespace": namespace}
    finally:
        conn.close()


# ── Internal helpers ───────────────────────────────────────────────────────────

def _to_memory_result(r: Dict[str, Any]) -> MemoryResult:
    """Convert recall result dict to MemoryResult schema."""
    raw_id = r.get("id") or r.get("memory_id")
    raw_norm = r.get("normalized_score")
    return MemoryResult(
        id=int(raw_id) if raw_id is not None else None,
        turn_id=str(r.get("turn_id", "")),
        timestamp=int(r.get("timestamp", 0)),
        who=str(r.get("who", "unknown")),
        layer=str(r.get("layer", "episodic")),
        summary=str(r.get("summary", ""))[:300],
        text=str(r.get("text", ""))[:4000],
        score=float(r.get("score", 0.0)),
        normalized_score=float(raw_norm) if raw_norm is not None else None,
        confidence=r.get("confidence"),
        strength=float(r.get("strength", 1.0)),
        is_ghost=bool(r.get("is_ghost", False)),
    )


def _resolve_memory_dicts(raw_tuples: List[tuple], top_k: int = 20) -> List[Dict[str, Any]]:
    """Convert (memory_id, score) tuples from RRFRetriever into full memory dicts."""
    if not raw_tuples:
        return []
    seen, unique_ids, id_to_score = set(), [], {}
    for mem_id, score in raw_tuples:
        if mem_id not in seen:
            seen.add(mem_id)
            unique_ids.append(mem_id)
            id_to_score[mem_id] = score
    conn = _create_nima_conn(timeout=5.0)
    try:
        placeholders = ",".join("?" * len(unique_ids))
        rows = conn.execute(
            f"SELECT id, turn_id, timestamp, who, layer, text, summary, is_ghost, strength, namespace "
            f"FROM memory_nodes WHERE id IN ({placeholders})",
            unique_ids,
        ).fetchall()
    finally:
        conn.close()
    id_to_row = {row[0]: row for row in rows}
    results = []
    for mem_id in unique_ids:
        if mem_id in id_to_row:
            row = id_to_row[mem_id]
            results.append({
                "memory_id": row[0], "id": row[0],
                "turn_id": str(row[1] or ""),
                "timestamp": row[2] or 0,
                "who": str(row[3] or "unknown"),
                "layer": str(row[4] or "episodic"),
                "text": str(row[5] or ""),
                "summary": str(row[6] or ""),
                "is_ghost": bool(row[7] or 0),
                "strength": float(row[8] or 1.0),
                "namespace": str(row[9] or "lilu"),
                "score": id_to_score.get(mem_id, 0.0),
            })
        if len(results) >= top_k:
            break
    return results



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
    try:
        conn = _create_nima_conn(timeout=3.0)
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


def _compute_dedup_hash(namespace: str, hour_bucket: int, text: str) -> str:
    """PR2b: Per-namespace, per-hour content hash for dedup detection.

    Returns a short SHA-256 prefix derived from the tuple
    (namespace, hour_bucket, normalized_text). Two writes that
    differ only in the hour bucket produce different hashes — the
    rolling 2-hour lookback in `_store_turn` catches the 23:59 →
    00:01 boundary case by checking BOTH the current hour's hash
    and the previous hour's hash before inserting.
    """
    import hashlib
    payload = f"{namespace}:{hour_bucket}:{text.strip()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


async def _store_turn(req: MemorizeRequest) -> Optional[int]:
    """
    Write conversation turn to graph.sqlite.
    Extracts input/output from messages, packages tool calls,
    then calls the existing Python storage layer.

    PR2b dedup: before inserting, computes a 2-hour rolling
    dedup_hash window over (namespace, current_hour_bucket, text)
    and (namespace, previous_hour_bucket, text). If either matches
    an existing row in the same namespace, returns that row's id
    instead of inserting a duplicate. This prevents double-saves
    of the same content within roughly an hour, including the
    23:59 → 00:01 boundary case.

    Returns the input memory_nodes.id on success (so callers can
    surface it to clients that need to reference the row later —
    e.g. nima_forget), None on skip/empty/failure.
    """
    import sqlite3
    import secrets

    # Extract last user→assistant exchange
    input_text = ""
    input_who = req.userId or "user"
    output_text = ""

    # Explicit namespace. Previously we relied on the memory_nodes
    # DEFAULT 'lilu' at the column level, which silently mistenanted
    # any non-'lilu' caller's writes into the 'lilu' bucket. Now every
    # row is tagged with the caller's userId (or 'lilu' when unset,
    # preserving legacy hook-path behavior).
    #
    # PR2b: also reject the admin sentinel as a real userId so no
    # human can squat on the cross-namespace admin label. The
    # rejection happens at the API layer in `/memorize` before the
    # request reaches this function — see the guard there.
    namespace = req.userId or "lilu"

    user_msgs = [m for m in req.messages if m.role == "user"]
    assistant_msgs = [m for m in req.messages if m.role == "assistant"]

    if user_msgs:
        last_user = user_msgs[-1]
        input_text = last_user.content[:8000]
        input_who = last_user.who or req.userId or "user"

    if assistant_msgs:
        output_text = assistant_msgs[-1].content[:8000]

    # Skip empty turns
    if not input_text and not output_text:
        return None


    turn_id = f"api_{int(time.time() * 1000)}_{secrets.token_hex(4)}"
    timestamp = int(time.time() * 1000)
    session_key = req.sessionKey or "nima-plugin"
    conversation_id = req.conversationId or ""

    summary_input = input_text[:200]
    summary_output = output_text[:250]

    # Brain-spatial: derive lobe from workspace path at ingest time (zero LLM cost)
    workspace_path = req.workspacePath or ""
    lobe = classify_lobe(workspace_path or None, input_who)
    
    # Infer memory_type from content heuristics (zero LLM cost)
    input_memory_type = infer_memory_type(input_text)
    input_cortex = classify_cortex(input_memory_type)
    output_memory_type = infer_memory_type(output_text)
    output_cortex = classify_cortex(output_memory_type)

    # PR2b: rolling 2-hour dedup window. Compute the hash for both
    # the current and previous hour bucket so a write at 00:00:30
    # still finds a duplicate written at 23:59:59 the day before.
    # If either matches an existing input row in the same namespace,
    # short-circuit and return that row's id.
    current_hour = timestamp // (60 * 60 * 1000)
    previous_hour = current_hour - 1
    dedup_hash_current = _compute_dedup_hash(namespace, current_hour, input_text)
    dedup_hash_previous = _compute_dedup_hash(namespace, previous_hour, input_text)

    # Task C2: serialize this hot-path writer through the process-wide
    # writer lock so concurrent /memorize requests cannot race for
    # SQLite's file lock under heavy load. Combined with A1 safety
    # pragmas this is the primary corruption-prevention boundary.
    from nima_core.storage.db_health import with_writer_lock
    try:
        conn = _create_nima_conn(timeout=5.0)
        try:
            _jm = conn.execute("PRAGMA journal_mode").fetchone()
            if not _jm or _jm[0].lower() != "wal":
                conn.execute("PRAGMA journal_mode=WAL")
            with with_writer_lock(db_path=NIMA_DB_PATH):
                conn.execute("BEGIN TRANSACTION")

                existing = conn.execute(
                    "SELECT id FROM memory_nodes "
                    "WHERE namespace = ? "
                    "  AND layer = 'input' "
                    "  AND is_ghost = 0 "
                    "  AND dedup_hash IN (?, ?) "
                    "ORDER BY id DESC LIMIT 1",
                    (namespace, dedup_hash_current, dedup_hash_previous),
                ).fetchone()
                if existing:
                    logger.info(
                        "_store_turn: dedup hit namespace=%r existing_id=%d (rolling 2h window)",
                        namespace, existing[0],
                    )
                    conn.commit()
                    return int(existing[0])

                cur = conn.execute(
                    """INSERT INTO memory_nodes
                       (timestamp, layer, text, summary, who, affect_json, session_key,
                        conversation_id, turn_id, fe_score, workspace_path, lobe, memory_type, cortex, namespace,
                        dedup_hash)
                       VALUES (?, 'input', ?, ?, ?, '{}', ?, ?, ?, 0.6, ?, ?, ?, ?, ?, ?)""",
                    (timestamp, input_text, summary_input, input_who,
                     session_key, conversation_id, turn_id, workspace_path, lobe, input_memory_type, input_cortex,
                     namespace, dedup_hash_current),
                )
                input_id = cur.lastrowid

                cur = conn.execute(
                    """INSERT INTO memory_nodes
                       (timestamp, layer, text, summary, who, affect_json, session_key,
                        conversation_id, turn_id, fe_score, workspace_path, lobe, memory_type, cortex, namespace)
                       VALUES (?, 'output', ?, ?, 'self', '{}', ?, ?, ?, 0.6, ?, ?, ?, ?, ?)""",
                    (timestamp, output_text, summary_output,
                     session_key, conversation_id, turn_id, workspace_path, lobe, output_memory_type, output_cortex,
                     namespace),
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
                logger.debug("_store_turn: committed turn_id=%s input_id=%d output_id=%d",
                             turn_id, input_id, output_id)

            # Phase 4: async MemCell extraction — fire-and-forget.
            # Enrichment tasks stay async because they call LLMs and can
            # take seconds. A background worker retries any that fail;
            # the row is marked extraction_status='pending' until a
            # worker pass confirms it.
            _track_task(_extract_and_persist(input_id, input_text))

            # Phase 4b: async NER extraction — fire-and-forget (entities + relations)
            _track_task(_extract_and_persist_ner(input_id, input_text))

            # Phase 5: async profile update — fire-and-forget
            _track_task(_update_profile(req.messages, req.userId, [input_id, output_id]))

            # Phase 6: async affect tagging — fire-and-forget
            _track_task(_detect_and_tag_affect(input_id, input_text))
            _track_task(_detect_and_tag_affect(output_id, output_text))

            # Phase 7: async Hebbian pattern recording — fire-and-forget
            _track_task(_record_hebbian_pattern(input_id, output_id))

        finally:
            conn.close()

        # Phase 8 (PR3): SYNC embedding at ingest. Batched single
        # ollama call for input+output, so a just-written memory is
        # immediately vec-searchable — closes the "write then
        # immediately recall" race the MCP path would otherwise hit
        # on Claude Desktop. Soft-fail: if ollama is transiently
        # unreachable, the row stays without an embedding and the
        # background enrichment worker picks it up on its next pass.
        await _embed_nodes_sync([
            (int(input_id), input_text) if input_text and input_text.strip() else None,
            (int(output_id), output_text) if output_text and output_text.strip() else None,
        ])

        # Newly stored memory invalidates the thalamic-route LRU so the
        # next retrieve() can see it. Cheap (timestamp flip); the read
        # path compares each cached entry's age against this stamp.
        try:
            if _retriever is not None:
                _retriever.invalidate_thalamic_cache()
        except Exception:
            pass

        return int(input_id) if input_id is not None else None
    except sqlite3.OperationalError as exc:
        logger.error("_store_turn: SQLite error: %s", exc)
        return None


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


async def _store_with_boundary(req: "MemorizeRequest") -> Optional[int]:
    """
    Phase 8: Boundary-aware storage.

    Checks whether the conversation segment is complete before storing.
    Buffers messages mid-topic; flushes when boundary is detected.

    Returns the input row id from _store_turn on flush, None when the
    segment is still buffering or on error. Matching _store_turn's
    contract so the /memorize handler can surface memory_id uniformly
    across both paths.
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
        return None  # Not yet time to store; buffered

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


async def _embed_and_index_node(node_id: int, text: str) -> None:
    """
    Phase 8: Generate embedding for a memory node and index it for vector search.
    Called as fire-and-forget from _store_turn so new memories are immediately
    visible to vector retrieval (without waiting for SOMNI dream consolidation).
    Updates both memory_nodes.embedding and the memories_vec vec0 virtual table.
    """
    try:
        from nima_core.embeddings import embed, EMBEDDING_DIM
        from nima_core.storage.unified_db import get_unified_conn, insert_memory_vec

        # Offload blocking Ollama HTTP call to a thread
        vec = await asyncio.to_thread(embed, text)
        if not vec or len(vec) != EMBEDDING_DIM or not any(v != 0.0 for v in vec):
            return
        emb_blob = struct.pack(f"{EMBEDDING_DIM}f", *vec)

        def _db_update() -> None:
            # Step 1: Write blob via stdlib sqlite3 to avoid sqlean+sqlite_vec
            # conn.close() WAL-checkpoint corruption under concurrent writers.
            conn = _create_nima_conn(timeout=5.0)
            try:
                conn.execute(
                    "UPDATE memory_nodes SET embedding = ? WHERE id = ?",
                    (emb_blob, node_id),
                )
                conn.commit()
            finally:
                conn.close()
            # Step 2: Write to memories_vec via sqlean conn *after* stdlib conn
            # is fully closed so there is no concurrent sqlean+stdlib WAL race.
            try:
                from nima_core.storage.unified_db import get_unified_conn, insert_memory_vec
                uconn = get_unified_conn()
                try:
                    insert_memory_vec(uconn, node_id, emb_blob)
                    uconn.commit()
                finally:
                    uconn.close()
            except Exception as _vec_exc:
                logger.debug(
                    "_embed_and_index_node: memories_vec insert non-fatal for node %d: %s",
                    node_id, _vec_exc,
                )

        # Offload blocking DB operations to a thread
        await asyncio.to_thread(_db_update)
    except Exception as exc:
        logger.debug("_embed_and_index_node: non-fatal for node %d: %s", node_id, exc)


async def _enrichment_worker_loop() -> None:
    """
    PR3: Background worker that retries stuck LLM enrichment.

    Every `_ENRICHMENT_WORKER_INTERVAL` seconds, scans for memory_nodes
    rows where:
      - text is non-empty
      - memory_type IS NULL (MemCell extraction never completed, or
        failed silently in the initial fire-and-forget call)
      - the row is at least 60 seconds old (giving the initial
        extraction task time to finish normally)

    For each stuck row, re-fires `_extract_and_persist` and
    `_extract_and_persist_ner` as fresh background tasks. The
    extraction functions themselves are idempotent — they'll
    overwrite any partial state — so repeated attempts are safe.

    Soft-fail semantics throughout: any error in the worker loop
    is logged and the loop continues to its next iteration.
    Cancelling the task (via lifespan shutdown) cleanly exits.
    """

    interval = _ENRICHMENT_WORKER_INTERVAL
    batch_size = _ENRICHMENT_WORKER_BATCH_SIZE

    while True:
        # Sleep BEFORE the first scan so startup isn't impacted by a
        # backlog spike. Cancellation during this sleep exits cleanly.
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            logger.info("[enrichment worker] cancelled during sleep, exiting")
            raise

        try:
            # Use an executor-thread connection so this loop never
            # blocks the main event loop on SQLite I/O.
            #
            # PR #257 review (coderabbit critical): the previous
            # `memory_type IS NULL` scan was broken because
            # `_store_turn` now writes `memory_type` at ingest time
            # via `infer_memory_type`. That meant the worker's
            # filter never matched a normal /memorize row and the
            # retry path was effectively dead code. Key the scan
            # off real pending-work signals instead:
            #
            #   - extraction_status != 'enriched'  — MemCell /
            #     NER extraction hasn't confirmed success. Covers
            #     rows where the initial async task silently
            #     failed (the extraction writes a status update
            #     on completion, so 'pending' after the cutoff
            #     window means something went wrong).
            #   - embedding IS NULL  — `_embed_nodes_sync` soft-
            #     failed during /memorize (ollama was transiently
            #     unreachable), so the row is persisted without
            #     a vector and needs re-embedding before it's
            #     recallable via the semantic signal.
            #
            # A stuck row can need either retry path, both, or
            # neither — we split the work and dispatch per-row
            # based on what's actually missing.
            #
            # PR #257 review (sourcery): ORDER BY id ASC so
            # under sustained load we drain the oldest stuck
            # rows first and don't starve them behind a steady
            # stream of new incoming work.
            def _scan_stuck_rows():
                conn = _create_nima_conn(timeout=3.0)
                try:
                    cutoff_ms = int(time.time() * 1000) - 60_000
                    ner_clause = (
                        "  OR COALESCE(ner_status,'pending') != 'enriched' "
                        if NER_ENABLED else ""
                    )
                    rows = conn.execute(
                        "SELECT id, text, extraction_status, "
                        "       (embedding IS NULL) AS needs_embed, "
                        "       COALESCE(ner_status,'pending') AS ner_status "
                        "FROM memory_nodes "
                        "WHERE text IS NOT NULL AND text != '' "
                        "  AND timestamp < ? "
                        "  AND layer = 'input' "
                        "  AND ( (extraction_status IS NULL "
                        "         OR extraction_status != 'enriched') "
                        "        OR embedding IS NULL "
                        + ner_clause +
                        ") "
                        "ORDER BY id ASC LIMIT ?",
                        (cutoff_ms, batch_size),
                    ).fetchall()
                    return rows
                finally:
                    conn.close()

            rows = await asyncio.to_thread(_scan_stuck_rows)

            if rows:
                n_extract = 0
                n_ner = 0
                n_embed = 0
                for (mem_id, text, ext_status, needs_embed, ner_status_val) in rows:
                    mid = int(mem_id)
                    if ext_status is None or ext_status != "enriched":
                        _track_task(_extract_and_persist(mid, text))
                        n_extract += 1
                    if NER_ENABLED and ner_status_val != "enriched":
                        _track_task(_extract_and_persist_ner(mid, text))
                        n_ner += 1
                    if needs_embed:
                        # Re-fire the sync embedding helper on a
                        # single-element batch so a transient
                        # ollama outage during /memorize recovers
                        # on the next worker pass.
                        _track_task(_embed_nodes_sync([(mid, text)]))
                        n_embed += 1
                logger.info(
                    "[enrichment worker] scanned %d stuck rows → "
                    "%d extraction retries, %d NER retries, %d embedding retries",
                    len(rows), n_extract, n_ner, n_embed,
                )
            else:
                logger.debug("[enrichment worker] no stuck rows")

        except asyncio.CancelledError:
            logger.info("[enrichment worker] cancelled, exiting loop")
            raise
        except Exception as exc:
            logger.warning("[enrichment worker] iteration error: %s", exc)


def _safe_env_int(name: str, default: int) -> int:
    """Parse an env var as int, falling back to `default` on
    missing/invalid values.

    PR #257 review (sourcery): direct `int(os.environ.get(...))`
    at import time would crash the server with `ValueError` for
    any non-numeric value (`"fast"`, `"60s"`, etc.). A
    misconfigured env should produce a warning in the log, not a
    hard startup failure.
    """
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        logger.warning(
            "[config] %s=%r is not a valid int — falling back to %d",
            name, raw, default,
        )
        return default


# Tunables for the enrichment worker. Overridable via env vars for
# test environments that want a faster cadence.
_ENRICHMENT_WORKER_INTERVAL = _safe_env_int("NIMA_ENRICHMENT_INTERVAL_SEC", 60)
_ENRICHMENT_WORKER_BATCH_SIZE = _safe_env_int("NIMA_ENRICHMENT_BATCH", 10)


def _enrichment_worker_enabled() -> bool:
    """Whether the enrichment worker should run on startup.

    Defaults to enabled. Set NIMA_ENRICHMENT_WORKER_ENABLED=0 (or "false"
    / "no" / "off") to skip it — useful for short-lived tests and
    read-only debug runs where an immediate backlog scan would add
    unwanted LLM traffic.
    """
    raw = os.environ.get("NIMA_ENRICHMENT_WORKER_ENABLED", "1").strip().lower()
    # Empty string is treated as "not explicitly disabled" and falls through
    # to the enabled default, matching the behavior when the var is unset.
    return raw not in ("0", "false", "no", "off")


# PR #257 review (sourcery nitpick): tighten the parameter type.
# `_embed_nodes_sync` is always called with `(node_id, text)` tuples
# or None sentinels (skip markers). Spelling the element type out
# makes the contract explicit and lets the static analyzer catch
# callers that try to pass `(text, node_id)` or a dict.
EmbedNodeEntry = Optional[Tuple[int, str]]


async def _embed_nodes_sync(nodes: List[EmbedNodeEntry]) -> None:
    """
    PR3: Embed a batch of new memory nodes synchronously at write time.

    Takes a list of (node_id, text) tuples (None entries are skipped)
    and does a single batched embed_batch() call to Ollama for the
    entire batch, then persists all embeddings in one connection.

    This is the synchronous replacement for the fire-and-forget
    _track_task(_embed_and_index_node(...)) pattern. The goal is
    that a newly-written memory is immediately vec-searchable —
    closing the "write then immediately recall" race on the MCP
    path (especially Claude Desktop, where the customer might save
    with `remember:` and query again in the next turn).

    Soft-fail semantics: if Ollama is transiently unreachable or
    the batched call errors, the memories stay persisted *without*
    embeddings and the background enrichment worker picks them up
    on its next pass. An absent embedding does not fail the write.
    """
    # Flatten out the None entries and build parallel lists for batch call
    real_nodes: List[Tuple[int, str]] = [n for n in nodes if n is not None]
    if not real_nodes:
        return

    try:
        from nima_core.embeddings import embed_batch, EMBEDDING_DIM
        from nima_core.storage.unified_db import get_unified_conn, insert_memory_vec
    except ImportError as exc:
        logger.warning("_embed_nodes_sync: embeddings module unavailable: %s", exc)
        return

    texts = [text for (_id, text) in real_nodes]
    node_ids = [nid for (nid, _t) in real_nodes]

    try:
        # Single batched HTTP call → N vectors back. Blocking I/O
        # offloaded to a thread so we don't stall the event loop.
        vectors = await asyncio.to_thread(embed_batch, texts)
    except Exception as exc:
        # RuntimeError from embeddings.py (Ollama unreachable, etc.)
        # — log and let the background worker retry later. Do NOT
        # fail the write.
        logger.warning(
            "_embed_nodes_sync: embedding %d nodes failed (will retry async): %s",
            len(node_ids), exc,
        )
        return

    # PR #257 review (coderabbit major): validate cardinality before
    # persisting. `embed_batch` is expected to return exactly one
    # vector per input text; a short or malformed response would
    # otherwise silently drop tail nodes and leave part of the batch
    # unindexed. Fail the whole batch so the background worker
    # picks it up on the next pass via the `embedding IS NULL`
    # check instead of half-persisting.
    if len(vectors) != len(node_ids):
        logger.warning(
            "_embed_nodes_sync: cardinality mismatch — embed_batch returned "
            "%d vectors for %d texts; dropping batch, background worker will retry",
            len(vectors), len(node_ids),
        )
        return

    # Pack into BLOBs and persist in one transaction.
    blobs: List[bytes] = []
    for vec in vectors:
        if not vec or len(vec) != EMBEDDING_DIM or not any(v != 0.0 for v in vec):
            blobs.append(b"")
        else:
            blobs.append(struct.pack(f"{EMBEDDING_DIM}f", *vec))

    def _persist() -> None:
        from nima_core.storage.db_health import with_writer_lock
        # Step 1: Write embedding blobs via stdlib sqlite3 under writer lock.
        # Avoids sqlean+sqlite_vec conn.close() WAL-checkpoint corruption.
        with with_writer_lock(db_path=NIMA_DB_PATH):
            conn = _create_nima_conn(timeout=5.0)
            try:
                for node_id, blob in zip(node_ids, blobs):
                    if not blob:
                        continue
                    conn.execute(
                        "UPDATE memory_nodes SET embedding = ? WHERE id = ?",
                        (blob, node_id),
                    )
                conn.commit()
            finally:
                conn.close()
        # Step 2: Write to memories_vec after stdlib conn is fully closed.
        # Uses sqlean (sqlite_vec) conn separately so there is no concurrent
        # sqlean+stdlib WAL race.
        try:
            from nima_core.storage.unified_db import get_unified_conn, insert_memory_vec
            uconn = get_unified_conn()
            try:
                for node_id, blob in zip(node_ids, blobs):
                    if blob:
                        insert_memory_vec(uconn, node_id, blob)
                uconn.commit()
            finally:
                uconn.close()
        except Exception as _vec_exc:
            logger.debug(
                "_embed_nodes_sync: memories_vec insert non-fatal: %s", _vec_exc
            )

    try:
        await asyncio.to_thread(_persist)
    except Exception as exc:
        logger.warning(
            "_embed_nodes_sync: persist failed for %d nodes (will retry async): %s",
            len(node_ids), exc,
        )


async def _extract_and_persist(memory_id: int, text: str) -> None:
    """
    Phase 4: Extract MemCell for a stored memory and persist structured fields back.
    Called as a fire-and-forget background task from _store_turn.

    PR #257 review (coderabbit critical): on success, flip
    `extraction_status` to 'enriched' so the background enrichment
    worker's `extraction_status != 'enriched'` scan can skip this
    row on future passes. Without this transition the worker would
    keep re-firing extraction on every iteration indefinitely.
    """
    try:
        from nima_core.cognition.memcell_extractor import MemCellExtractor

        extractor = MemCellExtractor()
        cell = await extractor.extract(text)
        extractor.persist_to_db(memory_id, cell)
        edges = extractor.create_graph_edges_from_cell(memory_id, cell)
        # Mark extraction as complete so the worker leaves this
        # row alone on its next scan.
        try:
            conn = _create_nima_conn(timeout=3.0)
            try:
                conn.execute(
                    "UPDATE memory_nodes SET extraction_status = 'enriched' "
                    "WHERE id = ?",
                    (memory_id,),
                )
                conn.commit()
            finally:
                conn.close()
        except Exception as status_exc:
            logger.debug(
                "_extract_and_persist: status update failed (non-fatal): %s",
                status_exc,
            )
        logger.debug(
            "_extract_and_persist: id=%d type=%s importance=%.2f edges=%d method=%s",
            memory_id, cell.memory_type, cell.importance_hint, edges, cell.extraction_method,
        )
    except Exception as exc:
        logger.debug("_extract_and_persist: non-fatal error: %s", exc)




async def _extract_and_persist_ner(memory_id: int, text: str) -> None:
    """
    Phase 4b: Extract NER entities and relations from text, persist to graph DB.
    Uses OmniCoder on ddorta via Ollama API with structured JSON output.
    Stores into: entities, knowledge_relations, memory_entities, ner_extraction_log

    Uses a single connection throughout with try/finally to prevent leaks.
    """
    import hashlib
    t0 = time.monotonic()
    log_id = None
    conn = None  # ensure conn is defined in except block even if early exception
    try:
        from nima_core.cognition.ontology import NIMA_ONTOLOGY

        now_ts = int(time.time())
        text_hash = hashlib.sha256(text.encode()).hexdigest()[:16]

        # Log the extraction attempt
        conn = _create_nima_conn(timeout=5.0)
        cur = conn.execute(
            "INSERT INTO ner_extraction_log (memory_id, text_hash, model_used, timestamp, attempted_at, status) "
            "VALUES (?, ?, ?, ?, ?, 'running')",
            (memory_id, text_hash, "omnicoder-ddorta", now_ts, now_ts),
        )
        log_id = cur.lastrowid
        conn.commit()

        # Use unified LLM client (NIMA_LLM_* env) for structured JSON output
        ontology_types = [t.get("name") for t in NIMA_ONTOLOGY.get("entity_types", [])]
        entity_types_str = ", ".join(ontology_types)

        system_prompt = (
            "You are a NER/RE system. Extract entities and relations from the text.\n"
            "Entity types: " + entity_types_str + ".\n"
            "Output ONLY valid JSON with no thinking blocks, no explanation."
        )
        user_prompt = (
            "Extract entities and relations from this text. "
            "Output JSON with entities (name, type) and relations (source, target, type) arrays.\n\n"
            "Text: " + text.strip()
        )

        from nima_core.config import NIMA_LLM_MODEL
        from nima_core.llm_client import llm_complete

        # Run blocking HTTP call off the event loop
        content_str = await asyncio.to_thread(
            lambda: llm_complete(
                prompt=user_prompt,
                model=NIMA_LLM_MODEL,
                max_tokens=800,
                timeout=25,
                system=system_prompt,
            )
        )
        if not content_str:
            raise RuntimeError("LLM returned empty content for NER extraction")

        payload = content_str.strip()
        if payload.startswith("```"):
            lines = payload.splitlines()
            lines = lines[1:] if lines else lines
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            payload = "\n".join(lines).strip()
            if payload.lower().startswith("json"):
                payload = payload[4:].lstrip()

        start = payload.find("{")
        end = payload.rfind("}")
        if start != -1 and end != -1 and end >= start:
            payload = payload[start : end + 1]

        result = json.loads(payload)
        entities = result.get("entities", [])
        relations = result.get("relations", [])

        if not entities and not relations:
            conn.execute(
                "UPDATE ner_extraction_log SET status='complete', entities_found=0, relations_found=0, "
                "latency_ms=? WHERE id=?",
                (int((time.monotonic() - t0) * 1000), log_id),
            )
            conn.commit()
            # Mark enriched so background worker doesn't re-queue this row
            try:
                _GraphRepository(db_path=str(NIMA_DB_PATH)).mark_ner_status(memory_id, "enriched")
            except Exception:
                pass
            return

        conn.execute("PRAGMA journal_mode=WAL")
        entities_added = 0
        relations_added = 0

        for ent in entities:
            name = str(ent.get("name", "")).strip().lower()
            etype = str(ent.get("type", "Entity")).strip()
            if not name:
                continue
            # Normalize to match GraphRepository._normalize_entity_name:
            # convert internal _/- separators to spaces, collapse whitespace.
            import re as _re_ner
            name = _re_ner.sub(r"(?<=[a-z0-9])[_\-](?=[a-z0-9])", " ", name)
            name = _re_ner.sub(r"\s+", " ", name).strip()
            if not name:
                continue
            # INSERT OR IGNORE: no-op on conflict after UNIQUE index lands (migration 002)
            conn.execute(
                "INSERT OR IGNORE INTO entities "
                "(name, type, first_seen, last_seen, occurrence_count) "
                "VALUES (?, ?, ?, ?, 1)",
                (name, etype, now_ts, now_ts),
            )
            row = conn.execute(
                "SELECT id FROM entities WHERE name=? AND type=?", (name, etype)
            ).fetchone()
            if not row:
                continue
            eid = row[0]
            conn.execute(
                "UPDATE entities SET occurrence_count=occurrence_count+1, last_seen=? WHERE id=?",
                (now_ts, eid),
            )
            conn.execute(
                "INSERT OR IGNORE INTO memory_entities "
                "(memory_id, entity_id, role, extraction_confidence, extracted_at) "
                "VALUES (?, ?, 'extracted', 0.9, ?)",
                (memory_id, eid, now_ts),
            )
            entities_added += 1

        for rel in relations:
            source = str(rel.get("source", "")).strip()
            target = str(rel.get("target", "")).strip()
            rtype = str(rel.get("type", "RELATED_TO")).strip()
            source_type = str(rel.get("source_type", "")).strip() or None
            target_type = str(rel.get("target_type", "")).strip() or None
            if not source or not target:
                continue
            # Scope by type if available, pick most recently seen entity
            if source_type:
                source_row = conn.execute(
                    "SELECT id FROM entities WHERE name = ? AND type = ? ORDER BY last_seen DESC LIMIT 1",
                    (source, source_type),
                ).fetchone()
            else:
                source_row = conn.execute(
                    "SELECT id FROM entities WHERE name = ? ORDER BY last_seen DESC LIMIT 1",
                    (source,),
                ).fetchone()
            if target_type:
                target_row = conn.execute(
                    "SELECT id FROM entities WHERE name = ? AND type = ? ORDER BY last_seen DESC LIMIT 1",
                    (target, target_type),
                ).fetchone()
            else:
                target_row = conn.execute(
                    "SELECT id FROM entities WHERE name = ? ORDER BY last_seen DESC LIMIT 1",
                    (target,),
                ).fetchone()
            if source_row and target_row:
                sid, tid = source_row[0], target_row[0]
                conn.execute(
                    "INSERT INTO knowledge_relations (source_entity_id, target_entity_id, "
                    "relation, confidence, memory_id, first_seen, occurrence_count) "
                    "VALUES (?, ?, ?, 0.9, ?, ?, 1)",
                    (sid, tid, rtype, memory_id, now_ts),
                )
                relations_added += 1

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        conn.execute(
            "UPDATE ner_extraction_log SET status='complete', entities_found=?, relations_found=?, "
            "latency_ms=?, entities_added=?, relations_added=? WHERE id=?",
            (len(entities), len(relations), elapsed_ms, entities_added, relations_added, log_id),
        )
        conn.commit()

        # Mark NER complete — stops background worker from re-firing this row
        try:
            _GraphRepository(db_path=str(NIMA_DB_PATH)).mark_ner_status(memory_id, "enriched")
        except Exception as _status_exc:
            logger.debug(
                "_extract_and_persist_ner: mark_ner_status non-fatal for id=%d: %s",
                memory_id, _status_exc,
            )

        logger.info(
            "_extract_and_persist_ner: id=%d entities=%d/%d relations=%d/%d elapsed=%dms",
            memory_id, entities_added, len(entities), relations_added, len(relations), elapsed_ms,
        )

    except Exception as exc:
        logger.warning("_extract_and_persist_ner: error on memory_id=%d: %s", memory_id, exc)
        try:
            _GraphRepository(db_path=str(NIMA_DB_PATH)).mark_ner_status(memory_id, "error")
        except Exception:
            pass
        if log_id:
            err_conn = _create_nima_conn(timeout=3.0)
            try:
                err_conn.execute(
                    "UPDATE ner_extraction_log SET status='failed', error=? WHERE id=?",
                    (str(exc)[:200], log_id),
                )
                err_conn.commit()
            except Exception:
                pass
            finally:
                err_conn.close()
    finally:
        if conn is not None:
            conn.close()


async def _detect_and_tag_affect(memory_id: int, text: str) -> None:
    """Async fire-and-forget: classify text affect via Ollama and tag memory."""
    try:
        from nima_core.storage.unified_db import store_memory_affective_tag

        ollama_base = NIMA_OLLAMA_BASE_URL
        model = NIMA_AFFECT_MODEL
        prompt = (
            "Classify the emotional affect in the following text using Panksepp's 7 primary affects. "
            "Return ONLY a JSON object: "
            '{"SEEKING":f,"RAGE":f,"FEAR":f,"LUST":f,"CARE":f,"PANIC":f,"PLAY":f} '
            f'Values 0.0-1.0. Text: "{text[:500]}"'
        )
        payload = json.dumps({"model": model, "prompt": prompt, "stream": False}).encode()

        import urllib.request

        def _call_ollama() -> dict:
            req = urllib.request.Request(
                f"{ollama_base}/api/generate",
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                return json.loads(resp.read())

        result = await asyncio.wait_for(asyncio.to_thread(_call_ollama), timeout=12.0)
        response_text = result.get("response", "")

        start = response_text.find("{")
        end = response_text.rfind("}") + 1
        if start == -1 or end == 0:
            logger.warning("_detect_and_tag_affect: no JSON in Ollama response for memory_id=%d", memory_id)
            return

        vector_dict = json.loads(response_text[start:end])
        affects = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
        vector = [float(vector_dict.get(a, 0.0)) for a in affects]

        positive = vector[0] + vector[4] + vector[6]  # SEEKING + CARE + PLAY
        negative = vector[1] + vector[2] + vector[5]  # RAGE + FEAR + PANIC
        if positive > negative + 0.2:
            valence = "positive"
        elif negative > positive + 0.2:
            valence = "negative"
        else:
            valence = "neutral"

        dominant = affects[vector.index(max(vector))]

        conn = _create_nima_conn(timeout=5.0)
        try:
            store_memory_affective_tag(conn, memory_id, vector, valence)
            conn.execute(
                "UPDATE memory_nodes SET affect_json = ? WHERE id = ?",
                (json.dumps({"dominant": dominant, "vector": vector}), memory_id),
            )
            conn.commit()
        finally:
            conn.close()

        logger.debug("_detect_and_tag_affect: tagged memory_id=%d dominant=%s valence=%s", memory_id, dominant, valence)

    except Exception as exc:
        logger.warning("_detect_and_tag_affect: failed for memory_id=%d: %s", memory_id, exc)


async def _record_hebbian_pattern(input_id: int, output_id: int) -> None:
    """Record a Hebbian response pattern after both memories are affect-tagged."""
    from nima_core.storage.unified_db import record_response_pattern
    max_attempts = 3
    for attempt in range(max_attempts):
        await asyncio.sleep(3 * (attempt + 1))  # 3s, 6s, 9s
        try:
            # Use stdlib sqlite3 (via _create_nima_conn) rather than
            # get_unified_conn (sqlean+sqlite_vec). This function only
            # needs plain SQL reads/writes — no vec0 operations. Using
            # sqlean+sqlite_vec here causes WAL corruption for subsequent
            # stdlib readers because conn.close() checkpoints sqlite_vec
            # shadow-table pages that stdlib cannot interpret.
            conn = _create_nima_conn(timeout=5.0)
            try:
                row_in = conn.execute(
                    "SELECT dominant_affect FROM memory_affective_tags WHERE memory_id = ?",
                    (input_id,),
                ).fetchone()
                row_out = conn.execute(
                    "SELECT dominant_affect FROM memory_affective_tags WHERE memory_id = ?",
                    (output_id,),
                ).fetchone()
                if not row_in or not row_out:
                    continue  # tags not ready yet
                topic_row = conn.execute(
                    "SELECT topic FROM memory_kernels WHERE memory_id = ? LIMIT 1",
                    (input_id,),
                ).fetchone()
                topic = (topic_row[0] or "general") if topic_row else "general"
                record_response_pattern(
                    conn,
                    user_affect_sig=row_in[0],
                    response_affect_sig=row_out[0],
                    context_topic=topic,
                    outcome="positive",
                    engagement_score=0.5,
                )
                conn.commit()
                logger.debug(
                    "_record_hebbian_pattern: recorded %s→%s topic=%s",
                    row_in[0], row_out[0], topic,
                )
                return
            finally:
                conn.close()
        except Exception as exc:
            logger.debug("_record_hebbian_pattern attempt %d failed: %s", attempt + 1, exc)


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
    # Derive uvicorn's log level from NIMA_LOG_LEVEL (default INFO) so
    # the API surface respects the same env knob as the rest of the
    # stack. The previous hardcoded "warning" value silently dropped
    # INFO-level retriever stats and worker iteration logs that are
    # the primary signal for in-prod performance debugging.
    uvicorn_log_level = NIMA_LOG_LEVEL.lower()
    if uvicorn_log_level not in ("critical", "error", "warning", "info", "debug", "trace"):
        uvicorn_log_level = "info"
    logger.info("NIMA API starting on %s:%d (log_level=%s)", host, port, uvicorn_log_level)
    uvicorn.run(app, host=host, port=port, log_level=uvicorn_log_level)


if __name__ == "__main__":
    main()
