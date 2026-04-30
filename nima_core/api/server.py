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
import hashlib
import json
import struct
from collections import OrderedDict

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
    NIMA_BOT_NAME,
    NIMA_DB_HEALTH_INTERVAL_SEC,
    NIMA_DB_PATH,
    NIMA_ENRICHMENT_BATCH,
    NIMA_ENRICHMENT_INTERVAL_SEC,
    NIMA_ENRICHMENT_WORKER_ENABLED,
    NIMA_FEDERATION_HUB_URL,
    NIMA_FEDERATION_NODE_ID,
    NIMA_FEDERATION_ROLE,
    NIMA_HOME,
    NIMA_LOG_LEVEL,
    NIMA_OLLAMA_BASE_URL,
    NIMA_REQUIRE_OLLAMA,
)
from nima_core.storage.graph_repository import GraphRepository as _GraphRepository  # noqa: E402
from nima_core.storage.status_constants import ExtractionStatus, NERStatus

# ── RRFRetriever instance cache (avoids per-request reinitalization) ──────
_retriever: "RRFRetriever | None" = None  # noqa: F821
_retriever_lock = asyncio.Lock()

# ── CorticalFilterEngine singleton (avoids per-request regex recompilation) ──
from nima_core.cognition.cortical_filter import CorticalFilterEngine
_region_engine = CorticalFilterEngine()

# ── Per-session affective state cache (LRU, bounded) ─────────────────────────
_AFFECT_CACHE_MAX: int = 50
_affect_systems: OrderedDict[str, Dict[str, Any]] = OrderedDict()

# ── In-process TTL cache for /affect/detect results ──────────────────────────
_affect_detect_cache: dict[str, tuple[dict, float]] = {}  # key -> (result, timestamp)
_AFFECT_DETECT_CACHE_TTL = 300.0
_AFFECT_DETECT_CACHE_MAX = 200


def _affect_cache_get(key: str) -> Optional[dict]:
    """Return cached detect result if still within TTL, else evict and return None."""
    entry = _affect_detect_cache.get(key)
    if entry and time.time() - entry[1] < _AFFECT_DETECT_CACHE_TTL:
        return entry[0]
    _affect_detect_cache.pop(key, None)
    return None


def _affect_cache_set(key: str, result: dict) -> None:
    """Store detect result; evicts oldest entry when at capacity."""
    if len(_affect_detect_cache) >= _AFFECT_DETECT_CACHE_MAX:
        oldest = min(_affect_detect_cache, key=lambda k: _affect_detect_cache[k][1])
        _affect_detect_cache.pop(oldest, None)
    _affect_detect_cache[key] = (result, time.time())


def _get_affect_system(session_key: str) -> Dict[str, Any]:
    """Return the affect state dict for session_key, creating it if absent (LRU)."""
    if session_key in _affect_systems:
        _affect_systems.move_to_end(session_key)
        return _affect_systems[session_key]
    state: Dict[str, Any] = {"session_key": session_key, "vector": None, "valence": "neutral"}
    _affect_systems[session_key] = state
    if len(_affect_systems) > _AFFECT_CACHE_MAX:
        _affect_systems.popitem(last=False)
    return state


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

    # ── Schema migration gate ────────────────────────────────────────────────
    # Bots used to launch with stale schemas, then crash at the first query
    # that needed a missing column. We now apply pending nima.db migrations
    # before any subsystem opens a connection. Race-safe via writer_lock so
    # two processes coming up together can't double-apply.
    #
    # Set NIMA_MIGRATIONS_AUTO=0 to skip (manual control, e.g. when running
    # an integration test against a fixture DB you've already migrated).
    if os.environ.get("NIMA_MIGRATIONS_AUTO", "1") not in ("0", "false", "False"):
        from nima_core.storage.migrations import nima_runner
        from nima_core.storage.open import writer_lock
        try:
            with writer_lock(timeout=30.0):
                pending = nima_runner.get_pending(nima_db_path=str(NIMA_DB_PATH))
                if pending:
                    logger.info(
                        "STARTUP: applying %d pending migration(s): %s",
                        len(pending),
                        [m.version for m in pending],
                    )
                    results = nima_runner.run(nima_db_path=str(NIMA_DB_PATH))
                    failed = [
                        r for r in results
                        if isinstance(r, dict) and r.get("status") == "failed"
                    ]
                    if failed:
                        # Fail fast rather than half-boot on a bad schema —
                        # a partially-migrated DB is worse than no DB.
                        raise RuntimeError(
                            f"STARTUP: {len(failed)} migration(s) failed; "
                            "see logs above. Refusing to start until schema is consistent."
                        )
                    logger.info("STARTUP: schema migrations applied cleanly")
                else:
                    logger.info("STARTUP: schema up to date (no pending migrations)")
        except TimeoutError as exc:
            # Log explicitly before re-raising — this is the strict startup
            # gate, and operators looking at the logs need the full context
            # (lock path, who's holding it) before the RuntimeError fires.
            logger.error(
                "STARTUP: could not acquire writer_lock within 30s: %s. "
                "Another process is holding the writer.lock — check for a "
                "stuck migration or hung backfill (lsof "
                "$NIMA_HOME/locks/writer.lock).",
                exc,
            )
            raise RuntimeError(
                f"STARTUP: could not acquire writer_lock within 30s: {exc}. "
                "Another process is holding it; check for a stuck migration "
                "or a hung backfill before retrying."
            ) from exc
    else:
        logger.info(
            "STARTUP: schema migrations skipped (NIMA_MIGRATIONS_AUTO=0). "
            "Run `python3 -m nima_core.storage.migrations.nima_runner` manually."
        )

    _db_health_monitor = DBHealthMonitor(
        db_path=NIMA_DB_PATH,
        interval_seconds=float(NIMA_DB_HEALTH_INTERVAL_SEC),
    )
    _db_health_monitor.start()
    logger.info("NIMA startup: db health monitor started")

    require_ollama = NIMA_REQUIRE_OLLAMA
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
    if NIMA_ENRICHMENT_WORKER_ENABLED:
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
    if NIMA_FEDERATION_ROLE == "leaf":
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
_hub_ner_worker = None
_hub_embedding_worker = None
_hub_er_worker = None
if NIMA_FEDERATION_ROLE == "hub":
    from nima_core.federation.hub_endpoints import router as federation_router
    app.include_router(federation_router)
    logger.info("NIMA startup: federation hub endpoints mounted at /federation/*")

    # Hub-side Apache AGE NER pipeline: ensure graph + start polling worker.
    try:
        from nima_core.config import NIMA_HUB_NER_ENABLED

        try:
            from nima_core.federation import pg_triggers
            pg_triggers.ensure_notify_triggers()
        except Exception as _trg_exc:
            logger.warning(
                "NIMA startup: NOTIFY trigger install failed (non-fatal): %s",
                _trg_exc,
            )

        if NIMA_HUB_NER_ENABLED:
            from nima_core.federation import pg_graph as _pg_graph
            from nima_core.federation.hub_ner_worker import HubNERWorker

            _graph_ok = False
            try:
                _pg_graph.ensure_graph_exists()
                _graph_ok = True
            except Exception as _graph_exc:
                logger.warning(
                    "NIMA startup: hub AGE graph bootstrap failed (NER worker not started): %s",
                    _graph_exc,
                )
            if _graph_ok:
                _hub_ner_worker = HubNERWorker()
                _hub_ner_worker.start()
                logger.info("NIMA startup: hub NER worker started")
            else:
                logger.warning(
                    "NIMA startup: hub NER worker skipped — AGE graph unavailable"
                )
        else:
            logger.info("NIMA startup: hub NER worker disabled via NIMA_HUB_NER_ENABLED=0")
    except Exception as _hub_ner_exc:
        logger.warning(
            "NIMA startup: hub NER worker init failed (non-fatal): %s",
            _hub_ner_exc,
        )

    # Hub embedding backfill: fill NULL embeddings for newly-ingested memories.
    try:
        from nima_core.federation.hub_embedding_worker import HubEmbeddingWorker
        _hub_embedding_worker = HubEmbeddingWorker()
        _hub_embedding_worker.start()
        logger.info("NIMA startup: hub embedding worker started")
    except Exception as _hub_emb_exc:
        logger.warning(
            "NIMA startup: hub embedding worker init failed (non-fatal): %s",
            _hub_emb_exc,
        )

    # Hub entity resolution worker: drains entity_resolution_pairs and
    # auto-merges / flags near-duplicate entities in the AGE graph.
    try:
        from nima_core.config import NIMA_HUB_ER_ENABLED
        if NIMA_HUB_ER_ENABLED:
            from nima_core.federation.hub_entity_resolver import HubEntityResolver
            _hub_er_worker = HubEntityResolver()
            _hub_er_worker.start()
            logger.info("NIMA startup: hub entity resolver started")
        else:
            logger.info(
                "NIMA startup: hub entity resolver disabled via NIMA_HUB_ER_ENABLED=0"
            )
    except Exception as _hub_er_exc:
        logger.warning(
            "NIMA startup: hub entity resolver init failed (non-fatal): %s",
            _hub_er_exc,
        )

    @app.on_event("shutdown")
    def _shutdown_hub_workers() -> None:
        """Stop hub NER, embedding, and entity-resolver background workers."""
        if _hub_ner_worker is not None:
            try:
                _hub_ner_worker.stop(timeout=10.0)
                logger.info("NIMA shutdown: hub NER worker stopped")
            except Exception as exc:
                logger.warning("NIMA shutdown: hub NER worker stop failed: %s", exc)
        if _hub_embedding_worker is not None:
            try:
                _hub_embedding_worker.stop(timeout=10.0)
                logger.info("NIMA shutdown: hub embedding worker stopped")
            except Exception as exc:
                logger.warning("NIMA shutdown: hub embedding worker stop failed: %s", exc)
        if _hub_er_worker is not None:
            try:
                _hub_er_worker.stop(timeout=10.0)
                logger.info("NIMA shutdown: hub entity resolver stopped")
            except Exception as exc:
                logger.warning(
                    "NIMA shutdown: hub entity resolver stop failed: %s", exc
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
    skipRerank: bool = Field(default=True)  # Phase 8: bypass reranking for latency-sensitive callers (default True = fast path; set False to enable Ollama reranker)
    # Brain-spatial pre-filters (all optional — omit for global search)
    lobe: Optional[str] = None      # Project/person/workspace domain
    region: Optional[str] = None    # Specific topic within lobe
    cortex: Optional[str] = None    # Memory type class (facts/events/discoveries/preferences/advice)
    # Affect-guided retrieval (all optional — omit for affect-neutral search)
    currentAffect: Optional[List[float]] = None  # 7D Panksepp vector from current session
    affectWeight: float = Field(default=0.5, ge=0.0, le=1.0)  # Blend weight for affect resonance boost
    formatMode: str = Field(default="hybrid")  # "raw" | "structured" | "hybrid" | "compact"

def _create_nima_conn(timeout: float = 5.0) -> sqlite3.Connection:
    """Create a NIMA-flavored SQLite connection.

    Routes through ``open_nima_db`` so every write path in the API uses
    the same sqlean+sqlite_vec+_CheckpointOnCloseConn stack as the
    long-lived retriever. Previously this opened a stdlib sqlite3 conn
    in the SAME process that held a long-lived sqlean+sqlite_vec
    conn (the _retriever created at startup). stdlib sqlite3 cannot
    interpret sqlite_vec shadow-table pages; once sqlite_vec's mmap
    populated those pages into the process address space, every
    subsequent stdlib write raised ``sqlite3.OperationalError: disk
    I/O error`` — surfaced in production as all /memorize calls
    returning ``stored=false message="Skipped (filtered)"``.

    Using ``open_nima_db`` here unifies the page-format interpretation
    across all conns in the process. SAFETY_PRAGMAS (including
    foreign_keys=ON and journal_mode=WAL) are applied automatically.
    NIMA custom SQL functions (json_changed_fields, etc.) are registered
    inside open_nima_db so all callers get them automatically.
    """
    from nima_core.storage import open_nima_db
    return open_nima_db(NIMA_DB_PATH, timeout=timeout)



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
    # ── Structured extraction fields (MemCell Phase 4) ──
    core_fact: Optional[str] = None
    entities: Optional[List[Any]] = None
    relationships: Optional[List[Dict[str, Any]]] = None
    topic: Optional[str] = None
    affect_signal: Optional[str] = None
    importance_hint: Optional[float] = None
    memory_type: Optional[str] = None
    lobe: Optional[str] = None
    region: Optional[str] = None
    cortex: Optional[str] = None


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
    profile_facts: Optional[List[Dict[str, Any]]] = None  # Phase 5: top ProfileManager facts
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
#
# Retrieval pipeline — order of operations:
#
#   1. Cortical pre-filter  — CorticalFilterEngine detects lobe/region/cortex from
#                             the query; HippocampalQueryBuilder turns them into a
#                             spatial SQL candidate-ID set (fast discard).
#   2. RRF signals          — RRFRetriever runs 7 signals in parallel:
#                             Vector (sqlite_vec cosine) | FTS5 keyword | Graph 2-hop |
#                             Hebbian boost | ResponsePatterns | Emotional | Entity
#   3. RRF fusion           — Reciprocal Rank Fusion (k=60) merges ranked lists.
#   4. Affect resonance     — If currentAffect (7D Panksepp vector) is provided,
#                             post-RRF score += affectWeight * affect_match_score.
#   5. Cross-encoder rerank — Optional (skipRerank=False AND NIMA_RERANK=1 AND
#                             first-stage elapsed < 500 ms). Ollama → DeepInfra fallback.
#   6. Normalisation        — Min-max score normalisation + high/medium/low bucket.
#   7. Return top_k         — Namespace/permission filter applied inside each signal.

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
        import nima_core.config as _nima_cfg
        rerank_requested = bool(_nima_cfg.NIMA_RERANK) and (not req.skipRerank)
        # Over-retrieve when reranking or affect-guided retrieval is active.
        # Affect boost needs a larger candidate pool so resonant memories that
        # rank outside plain top-k can be boosted into the final result set.
        base_k = max(req.topK * 3, 30) if rerank_requested else req.topK
        retrieve_k = max(base_k, req.topK * 6, 100) if req.currentAffect else base_k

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
        #   userId). Falls back to NIMA_FEDERATION_NODE_ID from
        #   ~/.nima/.env when the caller omits userId. No hardcoded
        #   tenant strings — identity comes from the environment.
        raw_user_id = (req.userId or "").strip()
        caller_user_id = raw_user_id or NIMA_FEDERATION_NODE_ID or ""
        if not caller_user_id:
            raise HTTPException(status_code=400, detail="userId is required (set NIMA_FEDERATION_NODE_ID in ~/.nima/.env)")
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
                        current_affect=req.currentAffect,
                    ),
                ),
                timeout=30.0,  # Raised from 3s: hebbian_rrf with 6 signals on 33k+ nodes can take 5–20s
            )
        except asyncio.TimeoutError:
            logger.warning("[retrieve] retriever.retrieve timed out after 30 s")
            return JSONResponse(status_code=503, content={"error": "NIMA retrieve timed out after 30 s", "ok": False})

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
                if resonance_map:
                    for r in raw_results:
                        rid = r.get("id")
                        resonance = resonance_map.get(rid, 0.0)
                        r["score"] = float(r.get("score", 0.0)) * (1.0 + req.affectWeight * resonance)
                    raw_results.sort(key=lambda r: r.get("score", 0.0), reverse=True)
            except Exception as exc:
                logger.warning("[retrieve] affect boost failed: %s", exc)

        # Phase 7+8: cross-encoder reranking — skipped if NIMA_RERANK=0 (server-wide),
        # skipRerank=True (per-request), or first-stage elapsed >= 500ms (latency guard).
        elapsed_first_stage = (time.monotonic() - t0) * 1000
        if (rerank_requested and len(raw_results) > 1 and elapsed_first_stage < 500):
            import asyncio as _asyncio
            _loop = _asyncio.get_running_loop()
            raw_results = await _loop.run_in_executor(
                None, lambda: _rerank_results(req.query, raw_results, req.topK)
            )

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

        # Phase 5: inject profile summary + facts if userId is provided
        profile_summary: Optional[str] = None
        profile_facts: Optional[List[Dict[str, Any]]] = None
        if req.userId:
            try:
                from nima_core.cognition.profile_manager import ProfileManager
                profile_summary = ProfileManager().get_summary(req.userId, max_facts=5)
                profile_facts = ProfileManager().get_top_facts(req.userId, max_facts=10)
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
            profile_facts=profile_facts,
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


# ── Diagnostics ────────────────────────────────────────────────────────────────
#
# Single source of truth for installation health. The same module backs the
# CLI doctor (`python3 -m nima_core.diagnostics`), the install-time gate, and
# this HTTP endpoint — so the fleet operator gets a uniform view whether they
# SSH to the bot or curl /diagnostics from a remote dashboard.

@app.get("/diagnostics")
async def diagnostics(
    only: Optional[str] = Query(
        None,
        description=(
            "Comma-separated subset of check names (e.g. db.integrity,env.required). "
            "Default runs all registered checks."
        ),
    ),
    strict: bool = Query(
        False,
        description=(
            "When true, the response status code is 503 if any check returned "
            "'error'. Returns 200 otherwise. Useful for liveness probes that "
            "should fail on broken installs."
        ),
    ),
) -> JSONResponse:
    """Run all registered diagnostics and return a structured report.

    Returns the same shape as ``python3 -m nima_core.diagnostics --json``.
    With ``strict=true`` and any error present, responds 503 so simple
    HTTP-status liveness probes can use a single endpoint.
    """
    from nima_core.diagnostics import registered_checks, run_all

    only_list: Optional[List[str]] = None
    if only:
        requested = [s.strip() for s in only.split(",") if s.strip()]
        registered = set(registered_checks())
        unknown = [n for n in requested if n not in registered]
        if unknown:
            return JSONResponse(
                status_code=400,
                content={
                    "error": "unknown check name(s)",
                    "unknown": unknown,
                    "available": sorted(registered),
                },
            )
        only_list = requested

    report = run_all(only=only_list)
    payload = report.to_dict()
    code = 503 if (strict and report.has_errors) else 200
    return JSONResponse(status_code=code, content=payload)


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


class AffectDetectRequest(BaseModel):
    text: str
    identity: str = ""
    fast: bool = False  # When True, skip LLM and use keyword fallback (~1ms, no Ollama)


@app.post("/precognitions/prepare", response_model=PreparePrecognitionsResponse)
async def prepare_precognitions() -> PreparePrecognitionsResponse:
    """Run a retrospective scan cycle and report active follow-up count.

    Non-blocking semantics: callers should fire-and-forget; degrades on failure
    rather than returning 500.
    """
    from nima_core.precognition import NimaPrecognition
    from nima_core.precognition.storage import FollowUpStore
    try:
        with NimaPrecognition(lookback_days=14, batch_size=40) as pc:
            cycle = pc.run_mining_cycle() or {}
        items = FollowUpStore(NIMA_DB_PATH).query_active(max_age_days=14, limit=5)
        # Propagate the actual cycle outcome when the engine reports one —
        # falling through to "ok if items else no_signal" hides real scan
        # failures and can even mark a failed run as "ok" because of stale
        # follow-up rows from a prior cycle.
        cycle_status = cycle.get("status")
        if cycle_status:
            status = str(cycle_status)
        else:
            status = "ok" if items else "no_signal"
        return PreparePrecognitionsResponse(
            status=status,
            precog_count=len(items),
            detail=cycle.get("reason"),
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
    from nima_core.precognition import NimaPrecognition
    from nima_core.precognition.context_generator import ContextGenerator
    from nima_core.precognition.storage import FollowUpStore

    try:
        precogs = FollowUpStore(NIMA_DB_PATH).query_active(max_age_days=14, limit=top_k)
    except Exception as exc:
        logger.warning("FollowUpStore.query_active failed: %s", exc)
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
        with NimaPrecognition() as pc:
            compact = pc.inject("") or None
    except Exception as exc:
        logger.debug("NimaPrecognition.inject failed: %s", exc)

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


@app.post("/affect/detect")
async def detect_affect(req: AffectDetectRequest) -> dict:
    """Return a 7D Panksepp affect vector for the supplied text.

    Uses the LLM (NIMA_AFFECT_MODEL via Ollama) when configured so clients
    get the same representation space as stored memory_affective_tags vectors.
    Falls back to keyword-based detection when no model is configured.

    fast=True skips the LLM entirely and uses keyword fallback (~1ms, never
    calls Ollama). Suitable for non-critical callers like hook scripts.

    Response: {"affect": [f0..f6], "dominant": str, "valence": str}
    """
    affects = _AFFECT_KEYS

    # fast=True: bypass LLM and cache entirely — keyword fallback only
    if req.fast:
        from nima_core.cognition.emotion_detection import detect_affect_from_text
        raw = detect_affect_from_text(req.text)
        vector = [float(raw.get(a, 0.0)) for a in affects]
        valence, dominant = _affect_valence_dominant(vector)
        return {"affect": vector, "dominant": dominant, "valence": valence}

    # Check in-process TTL cache before hitting Ollama
    cache_key = hashlib.sha256(req.text.encode()).hexdigest()[:16]
    cached = _affect_cache_get(cache_key)
    if cached is not None:
        return cached

    used_llm = False
    if NIMA_AFFECT_MODEL:
        try:
            vector = await _llm_detect_affect(req.text)
            used_llm = True
        except Exception as exc:
            logger.warning("detect_affect: LLM call failed, using keyword fallback: %s", exc)
            from nima_core.cognition.emotion_detection import detect_affect_from_text
            raw = detect_affect_from_text(req.text)
            vector = [float(raw.get(a, 0.0)) for a in affects]
    else:
        from nima_core.cognition.emotion_detection import detect_affect_from_text
        raw = detect_affect_from_text(req.text)
        vector = [float(raw.get(a, 0.0)) for a in affects]

    valence, dominant = _affect_valence_dominant(vector)
    result = {"affect": vector, "dominant": dominant, "valence": valence}
    if used_llm:
        _affect_cache_set(cache_key, result)
    return result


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
        # ── Structured extraction fields ──
        core_fact=r.get("core_fact"),
        entities=r.get("entities"),
        relationships=r.get("relationships"),
        topic=r.get("topic"),
        affect_signal=r.get("affect_signal"),
        importance_hint=r.get("importance_hint"),
        memory_type=r.get("memory_type"),
        lobe=r.get("lobe"),
        region=r.get("region"),
        cortex=r.get("cortex"),
    )


def _resolve_memory_dicts(raw_tuples: List[tuple], top_k: int = 20) -> List[Dict[str, Any]]:
    """"Convert (memory_id, score) tuples from RRFRetriever into full memory dicts."""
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
        # SECURITY FIX: Use fixed column list instead of dynamic _cols
        # to prevent SQL injection via column name manipulation.
        rows = conn.execute(
            "SELECT id, turn_id, timestamp, who, layer, text, summary, core_fact, entities, relationships, topic, affect_signal, importance_hint, memory_type, lobe, region, cortex, is_ghost, strength, namespace FROM memory_nodes WHERE id IN ("
            + placeholders
            + ")",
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
                # ── Structured extraction fields (MemCell Phase 4) ──
                "core_fact": str(row[7] or ""),
                "entities": _safe_json_load(row[8]),
                "relationships": _safe_json_load(row[9]),
                "topic": str(row[10] or ""),
                "affect_signal": str(row[11] or "neutral"),
                "importance_hint": float(row[12] or 0.5),
                "memory_type": str(row[13] or "episodic"),
                "lobe": str(row[14] or ""),
                "region": str(row[15] or ""),
                "cortex": str(row[16] or ""),
                # ── Existing fields ──
                "is_ghost": bool(row[17] or 0),
                "strength": float(row[18] or 1.0),
                "namespace": str(row[19] or NIMA_FEDERATION_NODE_ID or ""),
                "score": id_to_score.get(mem_id, 0.0),
            })
        if len(results) >= top_k:
            break
    return results


def _safe_json_load(val):
    """Parse JSON value safely, returning [] on failure."""
    if val is None:
        return []
    if isinstance(val, list):
        return val
    if isinstance(val, dict):
        return val
    try:
        return json.loads(val)
    except Exception:
        return []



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

    Uses sqlite3.connect on the module-level NIMA_DB_PATH so that tests can
    patch srv.NIMA_DB_PATH and have the override respected here. This is a
    read-only lookup path; server.py is in the sqlite ALLOWED list precisely
    for this pattern.
    """
    try:
        conn = sqlite3.connect(str(NIMA_DB_PATH), timeout=3.0)
        try:
            rows = conn.execute(
                "SELECT DISTINCT memory_id FROM tool_call_memories WHERE tool_name = ?",
                (tool_name,),
            ).fetchall()
        finally:
            conn.close()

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
        return results  # Degrade gracefully: table missing → return original results


_INGEST_NOISE_PATTERNS = (
    # Raw JSON blobs (API responses, NER extraction output stored verbatim)
    '{"memories":[',
    '"ner_status"',
    # OpenClaw internal context injections
    "<<<BEGIN_OPENCLAW_INTERNAL_CONTEXT>>>",
    "OpenClaw runtime context (internal):",
    "<<<END_OPENCLAW_INTERNAL_CONTEXT>>>",
    # Subagent / orchestration boilerplate
    "[Subagent Context]",
    "You are running as a subagent",
    "Results auto-announce to your requester",
    "This subagent session",
    "[Subagent Task]:",
    # NER / backfill status lines
    "Pending: ",
    "Enriched: ",
    "ner_status",
    # Process management noise
    "Process exited with code",
    "process still running",
    "command still running",
    "exec failed",
    "exec completed",
    "background task",
    # Heartbeat / system output
    "heartbeat.ok",
    "no action needed",
    "read heartbeat",
    # Affect / mood state dumps
    "dynamic affect",
    "mood: balanced",
    "affect state",
    "<media:audio>",
    "transcript:",
    # Pre-compaction / tool artifacts
    "pre-compaction",
    "tool result",
    "[system:",
    "queued message",
)

_INGEST_MIN_LENGTH = 20  # chars — below this nothing meaningful is being said


def _is_ingest_noise(text: str) -> bool:
    """Return True when text should be discarded at ingest time.

    Catches system/orchestration boilerplate, NER log output, and process
    management messages that pollute retrieval results when stored as memories.
    """
    if not text or len(text.strip()) < _INGEST_MIN_LENGTH:
        return True
    lower = text.lower()
    for pattern in _INGEST_NOISE_PATTERNS:
        if pattern.lower() in lower:
            return True
    return False


def _resolve_session_key(session_key: Optional[str], conversation_id: Optional[str]) -> str:
    """Return the effective session key: session_key → conversation_id → 'default'."""
    if (session_key or "").strip():
        return session_key.strip()
    if (conversation_id or "").strip():
        return conversation_id.strip()
    return "default"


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
    #
    # CRITICAL FIX: Fall back to "default" when both sources are empty
    # so writes can be read back (retrieval rejects empty namespaces).
    namespace = req.userId or NIMA_FEDERATION_NODE_ID or "default"

    user_msgs = [m for m in req.messages if m.role == "user"]
    assistant_msgs = [m for m in req.messages if m.role == "assistant"]

    if user_msgs:
        last_user = user_msgs[-1]
        input_text = last_user.content[:8000]
        input_who = last_user.who or req.userId or "user"

    # Mirror the input side: prefer the message-level `who` the plugin
    # stamped (post-PR #355 the openclaw plugin runs `agentSlotFrom`
    # for sibling-agent assistant turns and bot-name for main turns).
    # Falling back to NIMA_BOT_NAME keeps backwards compatibility for
    # callers that pre-date the plugin fix; final fallback is "self"
    # for parity with legacy storage.
    output_who = "self"
    if assistant_msgs:
        last_assistant = assistant_msgs[-1]
        output_text = last_assistant.content[:8000]
        output_who = last_assistant.who or NIMA_BOT_NAME or "self"

    # Skip empty turns
    if not input_text and not output_text:
        return None

    # Discard system/orchestration noise before it ever reaches the DB.
    # Both sides are checked independently — a noisy input paired with a
    # real assistant response still stores the output, and vice-versa.
    if _is_ingest_noise(input_text):
        input_text = ""
    if _is_ingest_noise(output_text):
        output_text = ""
    if not input_text and not output_text:
        return None

    turn_id = f"api_{int(time.time() * 1000)}_{secrets.token_hex(4)}"
    timestamp = int(time.time() * 1000)
    session_key = req.sessionKey or "nima-plugin"
    conversation_id = req.conversationId or ""

    summary_input = input_text[:200]
    summary_output = output_text[:250]

    # Federation push promotion. New conversation rows on a leaf-role
    # install with a configured hub need to land as 'pending' so
    # sync_daemon picks them up on the next push tick. The column
    # DEFAULT is 'local' — that's the right default for system-internal
    # writes (memory_pruner, dream consolidator, NER worker rows) which
    # take other code paths into memory_nodes and shouldn't federate.
    # _store_turn is the conversation turn path specifically — anything
    # flowing through here is operator/agent traffic that DOES federate.
    #
    # Pre-fix this was implicit: rows landed as 'local' and nothing
    # promoted them, so sync_daemon's WHERE federation_sync_status='pending'
    # query was always empty and the federation push pipeline was
    # silently dead for fresh writes on every leaf install.
    # Strip the hub URL before checking truthiness — a whitespace-only
    # NIMA_FEDERATION_HUB_URL would otherwise pass the bare-truthy test
    # and we'd queue rows as 'pending' forever against an unreachable
    # destination. .strip() returns "" for whitespace-only, which IS
    # falsy, so the row keeps the 'local' DEFAULT.
    _hub_url = (NIMA_FEDERATION_HUB_URL or "").strip()
    federation_status = (
        "pending"
        if NIMA_FEDERATION_ROLE == "leaf" and _hub_url
        else "local"
    )

    # Brain-spatial: derive lobe from workspace path at ingest time (zero LLM cost)
    workspace_path = req.workspacePath or ""
    lobe = classify_lobe(workspace_path or None, input_who)
    
    # Infer memory_type from content heuristics (zero LLM cost)
    input_memory_type = infer_memory_type(input_text)
    input_cortex = classify_cortex(input_memory_type)
    output_memory_type = infer_memory_type(output_text)
    output_cortex = classify_cortex(output_memory_type)

    # Brain-spatial: derive region from content via CorticalFilterEngine (zero LLM cost)
    input_region = _region_engine.detect_temporal_region(input_text)
    output_region = _region_engine.detect_temporal_region(output_text)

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
                        conversation_id, turn_id, fe_score, workspace_path, lobe, region, memory_type, cortex, namespace,
                        dedup_hash, federation_sync_status)
                       VALUES (?, 'input', ?, ?, ?, '{}', ?, ?, ?, 0.6, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (timestamp, input_text, summary_input, input_who,
                     session_key, conversation_id, turn_id, workspace_path, lobe, input_region, input_memory_type, input_cortex,
                     namespace, dedup_hash_current, federation_status),
                )
                input_id = cur.lastrowid

                cur = conn.execute(
                    """INSERT INTO memory_nodes
                       (timestamp, layer, text, summary, who, affect_json, session_key,
                        conversation_id, turn_id, fe_score, workspace_path, lobe, region, memory_type, cortex, namespace,
                        federation_sync_status)
                       VALUES (?, 'output', ?, ?, ?, '{}', ?, ?, ?, 0.6, ?, ?, ?, ?, ?, ?, ?)""",
                    (timestamp, output_text, summary_output, output_who,
                     session_key, conversation_id, turn_id, workspace_path, lobe, output_region, output_memory_type, output_cortex,
                     namespace, federation_status),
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
            _track_task(_ner_via_graph_repository(input_id, input_text))

            # Phase 5: async profile update — fire-and-forget
            _track_task(_update_profile(req.messages, req.userId, [input_id, output_id]))

            # Phase 6: async affect tagging — fire-and-forget
            _track_task(_detect_and_tag_affect(input_id, input_text))
            _track_task(_detect_and_tag_affect(output_id, output_text))

            # Phase 7: async Hebbian pattern recording — fire-and-forget
            # Skip when affect tagging is disabled: affect tags are never written
            # without NIMA_AFFECT_MODEL, so the retry loop would burn 18 s/request.
            if NIMA_AFFECT_MODEL:
                _track_task(_record_hebbian_pattern(input_id, output_id))

            # Phase 3 (wiring): async delta decay — fire-and-forget.
            # Decay the new memory by elapsed time since creation.
            # Every 100 memories a full batch pass runs (via cron/enrichment worker);
            # this per-memory decay catches the gap between writes.
            _track_task(_decay_memory_lite(int(input_id), timestamp))
            if output_id:
                _track_task(_decay_memory_lite(int(output_id), timestamp))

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
                _retriever.invalidate_thalamic_cache(namespace=namespace)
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
        # Preserve `who` through the boundary buffer. Without this, the
        # message-level who the openclaw plugin stamps gets dropped at
        # the dict-projection step and the eventual flushed _store_turn
        # falls back to the legacy "self"/userId default for assistant
        # turns.
        msgs_dicts = [
            {"role": m.role, "content": m.content, "who": m.who}
            for m in req.messages
        ]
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
            # Use the flushed buffer messages instead of the raw request messages.
            # Preserve `who` on the way out: BoundaryDetector stores raw dicts
            # without explicit projection, so the plugin-stamped who flows
            # through unchanged. _store_turn now reads it for both layers.
            if result.buffer_messages:
                flushed_req = MemorizeRequest(
                    messages=[
                        MessageItem(
                            role=m.get("role", "user"),
                            content=m.get("content", ""),
                            who=m.get("who"),
                        )
                        for m in result.buffer_messages
                    ],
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
      - extraction_status != 'done' (ExtractionStatus.DONE) or embedding IS NULL
      - the row is at least 60 seconds old (giving the initial
        extraction task time to finish normally)

    For each stuck row, re-fires `_extract_and_persist` and
    `_ner_via_graph_repository` as fresh background tasks. The
    extraction functions themselves are idempotent — they'll
    overwrite any partial state — so repeated attempts are safe.

    Circuit breaker: after _ENRICHMENT_WORKER_MAX_CONSEC_FAILURES
    consecutive DB errors, applies exponential backoff (up to
    _ENRICHMENT_WORKER_BACKOFF_MAX seconds) and skips iterations
    when the DB health monitor has flagged corruption.

    Cancelling the task (via lifespan shutdown) cleanly exits.
    """
    from nima_core.storage.db_health import get_db_health, DBHealthStatus

    batch_size = _ENRICHMENT_WORKER_BATCH_SIZE
    consecutive_failures = 0

    while True:
        # Exponential backoff after repeated failures; normal cadence otherwise.
        if consecutive_failures >= _ENRICHMENT_WORKER_MAX_CONSEC_FAILURES:
            exponent = consecutive_failures - _ENRICHMENT_WORKER_MAX_CONSEC_FAILURES
            sleep_sec = min(
                _ENRICHMENT_WORKER_INTERVAL * (2 ** exponent),
                _ENRICHMENT_WORKER_BACKOFF_MAX,
            )
        else:
            sleep_sec = _ENRICHMENT_WORKER_INTERVAL

        try:
            await asyncio.sleep(sleep_sec)
        except asyncio.CancelledError:
            logger.info("[enrichment worker] cancelled during sleep, exiting")
            raise

        # Gate on DB health before touching the database.
        if get_db_health(str(NIMA_DB_PATH)) is DBHealthStatus.CORRUPT:
            consecutive_failures += 1
            logger.warning(
                "[enrichment worker] skipping scan — DB marked CORRUPT "
                "(consecutive failures: %d, next sleep: %ds)",
                consecutive_failures,
                min(_ENRICHMENT_WORKER_INTERVAL * (2 ** max(0, consecutive_failures - _ENRICHMENT_WORKER_MAX_CONSEC_FAILURES)),
                    _ENRICHMENT_WORKER_BACKOFF_MAX),
            )
            continue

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
            #   - extraction_status != 'done' (ExtractionStatus.DONE)  — MemCell /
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
                        f"  OR COALESCE(ner_status,'{NERStatus.PENDING}') != '{NERStatus.ENRICHED}' "
                        if NER_ENABLED else ""
                    )
                    rows = conn.execute(
                        "SELECT id, text, extraction_status, "
                        "       (embedding IS NULL) AS needs_embed, "
                        f"       COALESCE(ner_status,'{NERStatus.PENDING}') AS ner_status "
                        "FROM memory_nodes "
                        "WHERE text IS NOT NULL AND text != '' "
                        "  AND timestamp < ? "
                        "  AND layer = 'input' "
                        "  AND ( (extraction_status IS NULL "
                        f"         OR extraction_status != '{ExtractionStatus.DONE}') "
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
                    if ext_status is None or ext_status != ExtractionStatus.DONE:
                        _track_task(_extract_and_persist(mid, text))
                        n_extract += 1
                    if NER_ENABLED and ner_status_val != NERStatus.ENRICHED:
                        _track_task(_ner_via_graph_repository(mid, text))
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
            consecutive_failures = 0  # reset circuit breaker on successful scan

        except asyncio.CancelledError:
            logger.info("[enrichment worker] cancelled, exiting loop")
            raise
        except Exception as exc:
            consecutive_failures += 1
            logger.warning(
                "[enrichment worker] iteration error (consecutive failures: %d): %s",
                consecutive_failures, exc,
            )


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
_ENRICHMENT_WORKER_INTERVAL = NIMA_ENRICHMENT_INTERVAL_SEC
_ENRICHMENT_WORKER_BATCH_SIZE = NIMA_ENRICHMENT_BATCH
# Circuit breaker: after this many consecutive failures, apply exponential backoff.
_ENRICHMENT_WORKER_MAX_CONSEC_FAILURES = 3
# Maximum backoff sleep between enrichment worker iterations (10 minutes).
_ENRICHMENT_WORKER_BACKOFF_MAX = 600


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
    `extraction_status` to 'done' (ExtractionStatus.DONE) so the background enrichment
    worker's `extraction_status != 'done'` scan can skip this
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
                    f"UPDATE memory_nodes SET extraction_status = '{ExtractionStatus.DONE}' "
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




async def _ner_via_graph_repository(memory_id: int, text: str) -> None:
    """Phase 4b: NER extraction via the canonical GraphRepository pipeline.

    Uses IncrementalEnricher → NERExtractor (proper ontology + LLMClient)
    → nima.db for entity storage, then flips ner_status in nima.db
    so the enrichment worker stops re-queuing this row.

    GraphRepository wraps get_unified_conn(), which requires the unified DB
    (nima.db) so that FK references to memory_nodes resolve correctly.
    Passing memory_graph.db instead created an orphaned schema with an empty
    memory_nodes table, silently dropping all entity→memory links.

    Replaces the old _extract_and_persist_ner which:
      - called the LLM without the full NIMA ontology
      - set PRAGMA journal_mode=WAL mid-connection
      - swallowed mark_ner_status errors silently
    """
    try:
        from nima_core.storage.incremental_enrichment import IncrementalEnricher
        from nima_core.cognition.ner_extractor import NERExtractor

        enricher = IncrementalEnricher(
            db_path=str(NIMA_DB_PATH),
            ner_extractor=NERExtractor(),
        )
        # _process_memory is synchronous (blocking LLM + DB) — run off event loop.
        await asyncio.to_thread(enricher.process_memory, memory_id, text)

        # Flip ner_status in nima.db so the enrichment worker leaves this row alone.
        try:
            _GraphRepository(db_path=str(NIMA_DB_PATH)).mark_ner_status(memory_id, NERStatus.ENRICHED)
        except Exception as status_exc:
            logger.warning(
                "_ner_via_graph_repository: mark_ner_status(enriched) failed for id=%d: %s",
                memory_id, status_exc,
            )

    except Exception as exc:
        logger.warning("_ner_via_graph_repository: error on memory_id=%d: %s", memory_id, exc)
        try:
            _GraphRepository(db_path=str(NIMA_DB_PATH)).mark_ner_status(memory_id, NERStatus.ERROR)
        except Exception as status_exc:
            logger.warning(
                "_ner_via_graph_repository: mark_ner_status(error) failed for id=%d: %s",
                memory_id, status_exc,
            )


_AFFECT_KEYS = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]


async def _llm_detect_affect(text: str) -> List[float]:
    """Call Ollama to get a 7D Panksepp affect vector for *text*.

    Returns a list of 7 floats (0.0-1.0) ordered by _AFFECT_KEYS.
    Raises on LLM failure so callers decide how to handle the error.
    """
    import urllib.request

    ollama_base = NIMA_OLLAMA_BASE_URL
    model = NIMA_AFFECT_MODEL
    prompt = (
        "Classify the emotional affect in the following text using Panksepp's 7 primary affects. "
        "Return ONLY a JSON object: "
        '{"SEEKING":f,"RAGE":f,"FEAR":f,"LUST":f,"CARE":f,"PANIC":f,"PLAY":f} '
        f'Values 0.0-1.0. Text: "{text[:500]}"'
    )
    # Reasoning-class cloud models (e.g. deepseek-v4-flash:cloud) emit
    # a `reasoning` preamble before content; defaults of 5s/10s/128 tokens
    # truncated everything. Bump generously: 1024 tokens for reasoning +
    # 7-affect JSON (some reasoning models emit several hundred tokens of
    # rationale before the JSON), 120s urlopen for cloud round-trip, 130s
    # outer wait_for so the inner urllib timeout fires first with a more
    # specific error rather than asyncio's generic TimeoutError.
    payload = json.dumps({
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {"num_predict": 1024, "temperature": 0.1},
    }).encode()

    def _call_ollama() -> dict:
        req = urllib.request.Request(
            f"{ollama_base}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read())

    result = await asyncio.wait_for(asyncio.to_thread(_call_ollama), timeout=130.0)
    response_text = result.get("response", "")

    vector_dict = _extract_affect_json_object(response_text)
    return [float(vector_dict.get(a, 0.0)) for a in _AFFECT_KEYS]


def _extract_affect_json_object(response_text: str) -> dict:
    """Find the affect JSON object in a (possibly reasoning-heavy) LLM response.

    Reasoning-class models (deepseek, cogito, R1-style) emit a prose
    preamble before the JSON answer, and that preamble routinely contains
    braces — code samples, set literals, even nested JSON in quoted text.
    The naïve `find('{') / rfind('}')` slice picks up the OUTERMOST braces
    across the whole response, which captures any earlier brace as the
    start point and yields invalid JSON.

    Strategy:
      1. If the entire response parses as JSON containing any affect key,
         use that. (Covers tidy non-reasoning models.)
      2. Otherwise scan from the LAST `}` backwards and find the matching
         `{` by depth, then attempt to parse that span. If parsing fails,
         keep walking back to find an earlier balanced span.

    Raises ValueError if no balanced `{...}` parses to a dict that
    contains ALL seven affect keys with numeric (int/float) values.
    Partial dicts (e.g. `{"FEAR": 0.9}` from a truncated response) are
    rejected so they can't slip through and get zero-filled into a
    plausible-looking 7D vector at the call site, which would corrupt
    affect tags written back to memory.
    """
    if not isinstance(response_text, str) or not response_text:
        raise ValueError("Empty Ollama response")

    def _is_complete_affect_dict(d: object) -> bool:
        return (
            isinstance(d, dict)
            and all(k in d for k in _AFFECT_KEYS)
            and all(isinstance(d[k], (int, float)) and not isinstance(d[k], bool) for k in _AFFECT_KEYS)
        )

    # Fast path — whole response is the JSON object.
    try:
        candidate = json.loads(response_text)
        if _is_complete_affect_dict(candidate):
            return candidate
    except (json.JSONDecodeError, ValueError):
        pass

    # Slow path — depth-walk from the last `}` to find a balanced span.
    last_close = response_text.rfind("}")
    while last_close != -1:
        depth = 0
        for i in range(last_close, -1, -1):
            c = response_text[i]
            if c == "}":
                depth += 1
            elif c == "{":
                depth -= 1
                if depth == 0:
                    span = response_text[i:last_close + 1]
                    try:
                        candidate = json.loads(span)
                    except (json.JSONDecodeError, ValueError):
                        break  # try an earlier `}` window
                    if _is_complete_affect_dict(candidate):
                        return candidate
                    break
        # Step left to find a prior `}` and try a shorter window.
        last_close = response_text.rfind("}", 0, last_close)

    raise ValueError(
        f"No complete affect JSON object found in Ollama response: {response_text[:200]!r}"
    )


def _affect_valence_dominant(vector: List[float]) -> tuple[str, str]:
    """Derive (valence, dominant) strings from a 7D affect vector."""
    positive = vector[0] + vector[4] + vector[6]  # SEEKING + CARE + PLAY
    negative = vector[1] + vector[2] + vector[5]  # RAGE + FEAR + PANIC
    if positive > negative + 0.2:
        valence = "positive"
    elif negative > positive + 0.2:
        valence = "negative"
    else:
        valence = "neutral"
    dominant = _AFFECT_KEYS[vector.index(max(vector))]
    return valence, dominant


async def _detect_and_tag_affect(memory_id: int, text: str) -> None:
    """Async fire-and-forget: classify text affect via Ollama and tag memory."""
    if not NIMA_AFFECT_MODEL:
        return  # No model configured — skip affect tagging
    try:
        from nima_core.storage.unified_db import store_memory_affective_tag

        vector = await _llm_detect_affect(text)
        valence, dominant = _affect_valence_dominant(vector)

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

        # Wire DynamicAffectSystem — fire-and-forget, never blocks tagging path
        try:
            import numpy as np
            from nima_core.cognition.dynamic_affect import get_affect_system, AFFECTS
            affect_dict = {AFFECTS[i]: float(vector[i]) for i in range(7)}
            identity = NIMA_BOT_NAME or "agent"
            system = get_affect_system(identity_name=identity)
            system.process_input(affect_dict, intensity=float(np.mean(vector)))
        except Exception as _das_exc:
            logger.debug("DynamicAffectSystem update failed: %s", _das_exc)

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


async def _decay_memory_lite(memory_id: int, timestamp_ms: int) -> None:
    """
    Phase 3 (wiring): lightweight per-memory decay.
    Computes exponential decay on a single memory using the elapsed time
    since ingest (timestamp_ms → now). Decays strength and marks is_ghost=1
    when strength drops below GHOST_THRESHOLD (0.05).
    """
    try:
        import math
        from nima_core.config import DELTA_DECAY_RATE, DELTA_GHOST_THRESH

        DECAY_RATE = float(DELTA_DECAY_RATE)
        GHOST_THRESH = float(DELTA_GHOST_THRESH)
        NOW_TS = int(time.time() * 1000)
        ONE_DAY_MS = 86_400_000

        days_elapsed = max(0.0, (NOW_TS - timestamp_ms) / ONE_DAY_MS)
        # Skip decay for memories younger than ~86 seconds — intended guard
        # to avoid re-processing very fresh writes that may still be settling.
        # NOTE: this means fresh memories never decay in normal operation; this
        # is a known limitation — either raise the threshold or remove the guard.
        if days_elapsed < 0.001:
            return

        conn = _create_nima_conn(timeout=3.0)
        try:
            row = conn.execute(
                "SELECT strength, uncertainty FROM memory_nodes WHERE id = ?",
                (memory_id,),
            ).fetchone()
            if not row:
                return

            current_strength = float(row[0] or 1.0)
            uncertainty = float(row[1] or 0.5) if row[1] is not None else 0.5

            certainty_factor = 1.0 - (0.5 * (1.0 - uncertainty))
            effective_decay = DECAY_RATE * certainty_factor
            new_strength = max(0.0, current_strength * math.exp(-effective_decay * days_elapsed))
            is_ghost = 1 if new_strength < GHOST_THRESH else 0

            conn.execute(
                "UPDATE memory_nodes SET strength=?, is_ghost=? WHERE id=?",
                (new_strength, is_ghost, memory_id),
            )
            conn.commit()
            logger.debug("_decay_memory_lite: id=%d days=%.3f str=%.4f→%.4f ghost=%d",
                         memory_id, days_elapsed, current_strength, new_strength, is_ghost)
        finally:
            conn.close()
    except Exception as exc:
        logger.debug("_decay_memory_lite: non-fatal: %s", exc)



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
