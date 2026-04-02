#!/usr/bin/env python3
"""
Dream Consolidator
==================
Main orchestrator for nightly memory consolidation.

Coordinates pattern detection, insight generation, and narrative creation
by delegating to specialized modules while managing state persistence.

The DreamConsolidator class provides:
  - State management (loading/saving insights, patterns, dream log)
  - Orchestration of pattern detection and insight generation
  - Database persistence
  - Query helpers for historical data

Usage:
    dc = DreamConsolidator(db_path="~/.nima/memory/nima.sqlite", bot_name="mybot")
    result = dc.run(hours=24, verbose=True)
    print(result["summary"])

Environment:
    NIMA_DB_PATH         Path to SQLite database
    NIMA_DATA_DIR        Base data directory (default: ~/.nima)
    NIMA_BOT_NAME        Bot identity (default: bot)
    NIMA_DREAM_HOURS     Lookback window in hours (default: 24)
    NIMA_MAX_INSIGHTS    Max insights to keep in memory (default: 500)
    NIMA_MAX_PATTERNS    Max patterns to keep in memory (default: 200)
    NIMA_MAX_DREAM_LOG   Max dream sessions to keep in log (default: 100)

Author: Lilu / nima-core
"""

from __future__ import annotations

import os
import json
import hashlib
import sqlite3
import logging
import threading
import time
from pathlib import Path
from datetime import datetime, timedelta, timezone
from collections import Counter, deque
from typing import Any, Dict, List, Optional, Tuple, Union

from .models import (
    Insight,
    Pattern,
    DreamSession,
    _utcnow,
    _now_str,
    _atomic_write_json,
)
from .domain_classifier import classify_domain, DOMAINS
from .pattern_detector import PatternDetector
from .insight_generator import InsightGenerator
from .narrative_generator import generate_dream_narrative, save_dream_markdown
from .db_operations import (
    open_connection,
    ensure_tables,
    load_memories,
    load_memories_authoritative,
    load_sqlite_turns,
)
from .vsa_blender import blend_dream_vector, has_numpy
from nima_core.storage.unified_db import (
    get_memories_by_entity,
    store_knowledge_extraction,
)

__all__ = [
    "DreamConsolidator",
    "MAX_INSIGHTS",
    "MAX_PATTERNS",
    "MAX_DREAM_LOG",
    "DEFAULT_HOURS",
]

logger = logging.getLogger(__name__)


# ── Paths ─────────────────────────────────────────────────────────────────────


def _base_dir() -> Path:
    """Get base data directory from environment or default to ~/.nima"""
    return Path(os.environ.get("NIMA_DATA_DIR", Path.home() / ".nima"))


def _default_db() -> Path:
    """Get default database path from environment or default location"""
    return Path(os.environ.get("NIMA_DB_PATH", _base_dir() / "memory" / "nima.sqlite"))


def _dreams_dir() -> Path:
    """Get dreams directory, creating it if needed"""
    d = _base_dir() / "dreams"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ── Constants ─────────────────────────────────────────────────────────────────

MAX_INSIGHTS = int(os.environ.get("NIMA_MAX_INSIGHTS", 500))
MAX_PATTERNS = int(os.environ.get("NIMA_MAX_PATTERNS", 200))
MAX_DREAM_LOG = int(os.environ.get("NIMA_MAX_DREAM_LOG", 100))
DEFAULT_HOURS = int(os.environ.get("NIMA_DREAM_HOURS", 24))
DEFAULT_NER_BACKFILL_LIMIT = int(os.environ.get("NIMA_NER_BACKFILL_LIMIT", 50))


# ── DreamConsolidator ─────────────────────────────────────────────────────────


class DreamConsolidator:
    """
    Full-featured nightly memory consolidation.

    Orchestrates pattern detection, insight generation, and narrative creation
    by delegating to specialized modules. Manages state persistence and provides
    query helpers for historical data.

    Example::

        dc = DreamConsolidator(db_path="~/.nima/memory/nima.sqlite", bot_name="mybot")
        result = dc.run(hours=24, verbose=True)
        print(result["summary"])
    """

    # DOMAINS exposed as class attr so subclasses can extend them
    DOMAINS: Dict[str, List[str]] = DOMAINS

    def __init__(
        self,
        db_path: Optional[Union[str, Path]] = None,
        bot_name: str = "bot",
        dry_run: bool = False,
        data_dir: Optional[Union[str, Path]] = None,
        memory_graph_path: Optional[Union[str, Path]] = None,
    ) -> None:
        """
        Initialize the DreamConsolidator.

        Args:
            db_path: Path to SQLite database (default: from env or ~/.nima/memory/nima.sqlite)
            bot_name: Bot identity for multi-bot environments (default: "bot")
            dry_run: If True, skip database writes and external API calls
            data_dir: Base data directory (default: from env or ~/.nima)
        """
        self.db_path = Path(db_path or _default_db()).expanduser()
        self.bot_name = bot_name or os.environ.get("NIMA_BOT_NAME", "bot")
        self.dry_run = dry_run
        self.data_dir = Path(data_dir or _base_dir()).expanduser()
        self.memory_graph_path = Path(
            memory_graph_path
            or os.environ.get(
                "NIMA_MEMORY_GRAPH_PATH",
                str(self.db_path),
            )
        ).expanduser()

        # State files
        self._dreams_dir = self.data_dir / "dreams"
        self._insights_f = self._dreams_dir / "insights.json"
        self._patterns_f = self._dreams_dir / "patterns.json"
        self._dream_log_f = self._dreams_dir / "dream_log.json"
        self._dreams_dir.mkdir(parents=True, exist_ok=True)

        # Bounded in-memory state (deques auto-prune oldest)
        self.insights: deque = deque(maxlen=MAX_INSIGHTS)
        self.patterns: deque = deque(maxlen=MAX_PATTERNS)
        self.dream_log: deque = deque(maxlen=MAX_DREAM_LOG)
        self._knowledge_miner = None

        self._lock = threading.Lock()
        self._load_state()

    # ── State persistence ─────────────────────────────────────────────────────

    def _load_json_deque(self, attr: str, filepath: Path, cls: Any) -> None:
        """Load a JSON-persisted deque of *cls* objects into ``self.<attr>``."""
        if not filepath.exists():
            return
        try:
            data = json.loads(filepath.read_text())
            for item in data.get(attr, []):
                try:
                    getattr(self, attr).append(cls.from_dict(item))
                except (TypeError, KeyError):
                    pass
            logger.debug(f"Loaded {len(getattr(self, attr))} {attr}")
        except (json.JSONDecodeError, IOError) as e:
            logger.warning(f"Could not load {attr}: {e}")

    def _load_dream_log_state(self) -> None:
        """Load persisted DreamSession records from the dream-log JSON file."""
        if not self._dream_log_f.exists():
            return
        try:
            data = json.loads(self._dream_log_f.read_text())
            for s in data.get("sessions", []):
                try:
                    self.dream_log.append(DreamSession.from_dict(s))
                except (TypeError, KeyError):
                    pass
        except (json.JSONDecodeError, IOError) as e:
            logger.warning(f"Could not load dream log: {e}")

    def _load_state(self) -> None:
        """Load persisted insights, patterns, and dream log from JSON files."""
        self._load_json_deque("insights", self._insights_f, Insight)
        self._load_json_deque("patterns", self._patterns_f, Pattern)
        self._load_dream_log_state()

    def _save_state(self) -> None:
        """Persist insights, patterns, and dream log to JSON files atomically."""
        if self.dry_run:
            return
        with self._lock:
            _atomic_write_json(
                self._insights_f,
                {
                    "insights": [i.to_dict() for i in self.insights],
                    "updated": _now_str(),
                },
            )
            _atomic_write_json(
                self._patterns_f,
                {
                    "patterns": [p.to_dict() for p in self.patterns],
                    "updated": _now_str(),
                },
            )
            _atomic_write_json(
                self._dream_log_f,
                {
                    "sessions": [s.to_dict() for s in self.dream_log],
                    "updated": _now_str(),
                },
            )

    # ── DB persistence ────────────────────────────────────────────────────────

    def _save_to_db(
        self,
        conn: sqlite3.Connection,
        insights: List[Insight],
        patterns: List[Pattern],
        session: DreamSession,
    ) -> None:
        """Persist insights, patterns, and session to database."""
        for ins in insights:
            conn.execute(
                """
                INSERT OR REPLACE INTO nima_insights
                (id, type, content, confidence, sources, domains,
                 timestamp, importance, bot_name)
                VALUES (?,?,?,?,?,?,?,?,?)
            """,
                (
                    ins.id,
                    ins.type,
                    ins.content,
                    ins.confidence,
                    json.dumps(ins.sources),
                    json.dumps(ins.domains),
                    ins.timestamp,
                    ins.importance,
                    self.bot_name,
                ),
            )

        for p in patterns:
            conn.execute(
                """
                INSERT OR REPLACE INTO nima_patterns
                (id, name, description, occurrences, domains, examples,
                 first_seen, last_seen, strength, bot_name)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
                (
                    p.id,
                    p.name,
                    p.description,
                    p.occurrences,
                    json.dumps(p.domains),
                    json.dumps(p.examples),
                    p.first_seen,
                    p.last_seen,
                    p.strength,
                    self.bot_name,
                ),
            )

        conn.execute(
            """
            INSERT INTO nima_dream_runs
            (session_id, started_at, ended_at, hours, memories_processed,
             patterns_found, insights_generated, top_domains,
             dominant_emotion, narrative, bot_name)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
            (
                session.id,
                session.started_at,
                session.ended_at,
                session.hours,
                session.memories_processed,
                session.patterns_found,
                session.insights_generated,
                json.dumps(session.top_domains),
                session.dominant_emotion,
                session.narrative,
                self.bot_name,
            ),
        )

        conn.commit()

    # ── Internal helpers ──────────────────────────────────────────────────────

    @staticmethod
    def _compute_top_domains(memories: List[Dict[str, Any]]) -> List[str]:
        """Return the top 3 domain labels across all memories."""
        domain_counter: Counter = Counter()
        for m in memories:
            text = m.get("text") or m.get("summary") or ""
            for d in classify_domain(text):
                domain_counter[d] += 1
        return [d for d, _ in domain_counter.most_common(3)]

    @staticmethod
    def _compute_dominant_emotion(memories: List[Dict[str, Any]]) -> Optional[str]:
        """Return the most frequent dominant_emotion across memories, or None."""
        emotion_counter: Counter = Counter()
        for m in memories:
            e = m.get("dominant_emotion")
            if e:
                emotion_counter[e] += 1
        return emotion_counter.most_common(1)[0][0] if emotion_counter else None

    def _build_run_result(
        self,
        session_id: str,
        memories: List[Dict[str, Any]],
        new_patterns: List[Pattern],
        new_insights: List[Insight],
        top_domains: List[str],
        dominant_emotion: Optional[str],
        narrative: Optional[str],
        darwin_stats: Dict[str, Any],
        summary: str,
    ) -> Dict[str, Any]:
        """Assemble and return the result dict from a completed run."""
        return {
            "session_id": session_id,
            "memories_in": len(memories),
            "patterns": len(new_patterns),
            "insights": len(new_insights),
            "top_domains": top_domains,
            "dominant_emotion": dominant_emotion,
            "narrative": narrative,
            "vsa_available": has_numpy(),
            "insight_details": [
                {"type": i.type, "domain": i.domains, "content": i.content[:120]}
                for i in new_insights
            ],
            "pattern_details": [
                {"name": p.name, "strength": p.strength, "occurrences": p.occurrences}
                for p in new_patterns[:10]
            ],
            "summary": summary,
            "dry_run": self.dry_run,
            "darwinism": darwin_stats,
        }

    def _persist_run(
        self,
        conn: sqlite3.Connection,
        new_insights: List[Insight],
        new_patterns: List[Pattern],
        session: DreamSession,
        narrative: Optional[str],
        verbose: bool,
    ) -> None:
        """Write run results to DB, state files, markdown journal, and optional DB sync."""
        self._save_to_db(conn, new_insights, new_patterns, session)
        self._save_state()
        if narrative:
            save_dream_markdown(narrative, session, self._dreams_dir)
        try:
            from nima_core.dream_db_sync import sync_all as dream_sync

            sync_results = dream_sync(verbose=verbose)
            if verbose:
                logger.info(f"Dream DB sync: {sync_results}")
        except Exception as sync_err:
            logger.warning(f"Dream DB sync failed (non-fatal): {sync_err}")

    def _run_darwinism(self, verbose: bool) -> Dict[str, Any]:
        """Run Darwinian memory consolidation; return stats dict."""
        stats = {"clusters_found": 0, "ghosted": 0}
        try:
            from nima_core.darwinism import DarwinianEngine

            if str(self.db_path).endswith(".lbug"):
                darwin = DarwinianEngine(
                    db_path=str(self.db_path),
                    skip_llm=False,
                    dry_run=False,
                )
                stats = darwin.run_cycle(seeds=5)
            elif verbose:
                logger.info("Darwinism skipped: non-Ladybug DB path")
            if verbose:
                logger.info(
                    f"Darwinism: {stats['clusters_found']} clusters, "
                    f"{stats['ghosted']} memories ghosted."
                )
        except Exception as e:
            logger.warning(f"Darwinian cycle skipped: {e}")
        return stats

    def _build_memory_text_lookup(
        self, memories: List[Dict[str, Any]]
    ) -> Dict[int, str]:
        lookup: Dict[int, str] = {}

        for index, memory in enumerate(memories):
            text = str(
                memory.get("text")
                or memory.get("summary")
                or memory.get("what")
                or memory.get("raw_text")
                or memory.get("context")
                or ""
            ).strip()
            if not text:
                continue

            lookup.setdefault(index, text)

            memory_id = memory.get("id")
            if isinstance(memory_id, int):
                lookup.setdefault(memory_id, text)
            elif isinstance(memory_id, str) and memory_id.isdigit():
                lookup.setdefault(int(memory_id), text)

        return lookup

    def _build_memory_id_lookup(self, memories: List[Dict[str, Any]]) -> Dict[int, int]:
        lookup: Dict[int, int] = {}
        for index, memory in enumerate(memories):
            memory_id = memory.get("id")
            if isinstance(memory_id, int):
                lookup[index] = memory_id
                lookup[memory_id] = memory_id
            elif isinstance(memory_id, str) and memory_id.isdigit():
                mid = int(memory_id)
                lookup[index] = mid
                lookup[mid] = mid
        return lookup

    def _backfill_ner_memories(
        self, conn: sqlite3.Connection, memories: List[Dict[str, Any]], verbose: bool
    ) -> Dict[str, int]:
        stats = {
            "requested": 0,
            "processed": 0,
            "enriched": 0,
            "skipped": 0,
            "failed": 0,
        }

        if self.dry_run or os.environ.get("NIMA_NER_BACKFILL_ENABLED", "1") != "1":
            return stats

        try:
            from nima_core.cognition.knowledge_miner import KnowledgeMiner
            from nima_core.cognition.ontology import NIMA_ONTOLOGY
            from nima_core.llm_adapter import NIMALLMAdapter
            from nima_core.storage.unified_db import (
                get_graph_entity,
                get_unified_conn,
                log_extraction,
                upsert_edge,
            )

            graph_conn = get_unified_conn(
                str(self.memory_graph_path) if self.memory_graph_path else None
            )
            try:
                pending = graph_conn.execute(
                    """
                    SELECT mn.id, mn.text, mn.summary, mn.layer, mn.workspace_path
                    FROM memory_nodes mn
                    LEFT JOIN memory_kernels mk ON mk.memory_id = mn.id
                    WHERE mn.is_ghost = 0
                      AND mk.memory_id IS NULL
                    ORDER BY mn.timestamp DESC
                    LIMIT ?
                    """,
                    (DEFAULT_NER_BACKFILL_LIMIT,),
                ).fetchall()

                if not pending:
                    pending = graph_conn.execute(
                        """
                        SELECT DISTINCT me.memory_id, NULL, NULL, 'episodic', NULL
                        FROM memory_entities me
                        WHERE me.enriched_at IS NULL
                        ORDER BY me.memory_id
                        LIMIT ?
                        """,
                        (DEFAULT_NER_BACKFILL_LIMIT,),
                    ).fetchall()

                stats["requested"] = len(pending)
                if not pending:
                    return stats

                memory_lookup = self._build_memory_text_lookup(memories)
                memory_id_lookup = self._build_memory_id_lookup(memories)
                if self._knowledge_miner is None:
                    self._knowledge_miner = KnowledgeMiner(llm_client=NIMALLMAdapter())

                for row in pending:
                    memory_idx = int(row[0])
                    memory_id = memory_id_lookup.get(memory_idx, memory_idx)
                    text = str(
                        row[1] or row[2] or memory_lookup.get(memory_idx, "")
                    ).strip()
                    if not text:
                        stats["skipped"] += 1
                        continue

                    started = time.perf_counter()
                    try:
                        graph_conn.execute("BEGIN IMMEDIATE")
                        graph_conn.execute(
                            """
                            INSERT INTO memory_nodes (id, timestamp, layer, text, who, created_at)
                            SELECT ?, ?, ?, ?, ?, ?
                            WHERE NOT EXISTS (
                                SELECT 1 FROM memory_nodes WHERE id = ?
                            )
                            """,
                            (
                                memory_id,
                                int(datetime.now(timezone.utc).timestamp() * 1000),
                                str(row[3] or "episodic"),
                                text,
                                "dream_consolidator",
                                int(datetime.now(timezone.utc).timestamp() * 1000),
                                memory_id,
                            ),
                        )
                        result = self._knowledge_miner.extract(text, NIMA_ONTOLOGY)
                        latency_ms = int((time.perf_counter() - started) * 1000)

                        kernel_payload = {
                            "core_fact": text[:240],
                            "memory_type": str(row[3] or "episodic"),
                            "topic": None,
                            "importance_hint": None,
                            "entities_json": json.dumps(result.get("entities", [])),
                            "relations_json": json.dumps(result.get("relations", [])),
                        }
                        entities_payload = [
                            {
                                "name": entity.get("name", ""),
                                "type": entity.get("type", "Entity"),
                                "attributes": entity.get("attributes", {}),
                                "workspace_path": row[4],
                            }
                            for entity in result.get("entities", [])
                            if entity.get("name")
                        ]
                        relations_payload = [
                            {
                                "source": relation.get("source", ""),
                                "target": relation.get("target", ""),
                                "relation": relation.get("type", "RELATED_TO"),
                                "fact": relation.get("fact", ""),
                                "confidence": 1.0,
                            }
                            for relation in result.get("relations", [])
                            if relation.get("source") and relation.get("target")
                        ]

                        store_knowledge_extraction(
                            graph_conn,
                            memory_id=memory_id,
                            kernel=kernel_payload,
                            entities=entities_payload,
                            relations=relations_payload,
                            extraction_latency_ms=latency_ms,
                        )

                        for relation in relations_payload:
                            source_entity = get_graph_entity(
                                relation["source"],
                                conn=graph_conn,
                            )
                            target_entity = get_graph_entity(
                                relation["target"],
                                conn=graph_conn,
                            )
                            if not source_entity or not target_entity:
                                continue
                            upsert_edge(
                                source_id=int(source_entity["id"]),
                                target_id=int(target_entity["id"]),
                                relationship=str(relation["relation"]),
                                fact=str(relation.get("fact", "")),
                                directed=True,
                                ner_source=True,
                                conn=graph_conn,
                            )

                        graph_conn.execute(
                            """
                            UPDATE memory_entities
                            SET enriched_at = ?
                            WHERE memory_id = ? AND enriched_at IS NULL
                            """,
                            (datetime.now(timezone.utc).isoformat(), memory_id),
                        )

                        log_extraction(
                            memory_id=memory_id,
                            text_hash=hashlib.sha256(text.encode()).hexdigest()[:16],
                            entities_found=len(result.get("entities", [])),
                            relations_found=len(result.get("relations", [])),
                            model_used="nima-ner",
                            latency_ms=latency_ms,
                            status="success",
                            entities_added=len(entities_payload),
                            relations_added=len(relations_payload),
                            conn=graph_conn,
                        )

                        graph_conn.commit()

                        stats["processed"] += 1
                        if result.get("entities") or result.get("relations"):
                            stats["enriched"] += 1
                    except Exception as exc:
                        if graph_conn.in_transaction:
                            graph_conn.rollback()
                        stats["failed"] += 1
                        logger.warning(
                            "Dream NER backfill failed for memory %s: %s",
                            memory_id,
                            exc,
                        )

                if verbose and stats["requested"]:
                    logger.info(
                        "NER backfill: requested=%d processed=%d enriched=%d skipped=%d failed=%d",
                        stats["requested"],
                        stats["processed"],
                        stats["enriched"],
                        stats["skipped"],
                        stats["failed"],
                    )
            finally:
                graph_conn.close()
        except Exception as exc:
            logger.warning("NER backfill unavailable: %s", exc)

        return stats

    def _detect_entity_cross_memory_patterns(
        self, conn: sqlite3.Connection, hours: int
    ) -> List[Pattern]:
        """Detect patterns from entity occurrences across memories.

        Note: This queries the memory graph (if available), not the dream DB.
        """
        if not self.memory_graph_path or not self.memory_graph_path.exists():
            return []

        try:
            from nima_core.storage.unified_db import get_unified_conn

            mg_conn = get_unified_conn(str(self.memory_graph_path))
            try:
                since_ms = int(datetime.now(timezone.utc).timestamp() * 1000) - (
                    hours * 3600 * 1000
                )
                rows = mg_conn.execute(
                    """
                    SELECT e.name, e.type, COUNT(DISTINCT me.memory_id) AS mention_count
                    FROM entities e
                    JOIN memory_entities me ON me.entity_id = e.id
                    WHERE me.memory_id IN (
                        SELECT id FROM memory_nodes WHERE is_ghost = 0 AND timestamp >= ?
                    )
                    GROUP BY e.id, e.name, e.type
                    HAVING mention_count >= 2
                    ORDER BY mention_count DESC
                    LIMIT 20
                    """,
                    (since_ms,),
                ).fetchall()
            finally:
                mg_conn.close()
        except Exception:
            return []

        patterns: List[Pattern] = []
        now_iso = _now_str()
        for name, entity_type, mention_count in rows:
            related_memories = get_memories_by_entity(
                conn,
                entity_name=str(name),
                entity_type=str(entity_type),
                limit=20,
            )
            if len(related_memories) < 2:
                continue

            examples = [
                str(memory.get("core_fact") or memory.get("text") or "")[:140]
                for memory in related_memories[:3]
            ]
            pattern_id = hashlib.sha256(
                f"entity:{name}:{entity_type}".encode()
            ).hexdigest()[:12]
            patterns.append(
                Pattern(
                    id=f"ent-{pattern_id}",
                    name=f"Entity recurrence: {name}",
                    description=(
                        f"{name} ({entity_type}) appears across {mention_count} memories "
                        "and forms a recurring cross-memory signal."
                    ),
                    occurrences=int(mention_count),
                    domains=classify_domain(" ".join(examples)),
                    examples=examples,
                    first_seen=now_iso,
                    last_seen=now_iso,
                    strength=min(1.0, float(mention_count) / 8.0),
                )
            )

        return patterns

    # ── Main run ──────────────────────────────────────────────────────────────

    def _load_memories_from_conn(
        self, conn: sqlite3.Connection, hours: int, verbose: bool
    ) -> List[Dict[str, Any]]:
        """Load memories from *conn* using both table schemas.

        Returns the memory list, or an empty list if nothing is found.
        Logs the count when *verbose* is True.
        """
        memories, authoritative = load_memories_authoritative(conn, hours)
        if not memories and not authoritative:
            memories = load_sqlite_turns(conn, hours)
        if memories and verbose:
            logger.info(f"Loaded {len(memories)} memories ({hours}h window).")
        return memories

    def _blend_vsa_vector(
        self, memories: List[Dict[str, Any]], verbose: bool
    ) -> Optional[Any]:
        """Blend a VSA dream vector from available embeddings (requires numpy).

        Returns the blended vector, or None when numpy is unavailable or no
        embeddings are present.  The return value is reserved for future use
        (pattern anchoring, etc.).
        """
        if not has_numpy():
            return None
        embeddings = [m.get("embedding") for m in memories if m.get("embedding")]
        if not embeddings:
            return None
        vector = blend_dream_vector(embeddings)
        if verbose:
            logger.info(f"VSA dream vector blended from {len(embeddings)} embeddings.")
        return vector

    def _detect_patterns_and_insights(
        self, memories: List[Dict[str, Any]], verbose: bool
    ) -> Tuple[List[Pattern], List[Insight]]:
        """Run pattern detection and insight generation on *memories*.

        Syncs the updated pattern deque back to *self.patterns* and extends
        *self.insights* with the new insights.

        Returns ``(new_patterns, new_insights)``.
        """
        detector = PatternDetector(list(self.patterns))
        new_patterns = detector.detect_patterns(memories)
        self.patterns = deque(detector.patterns, maxlen=MAX_PATTERNS)
        if verbose:
            logger.info(f"Found {len(new_patterns)} new patterns.")

        generator = InsightGenerator()
        new_insights = generator.generate_insights(memories, new_patterns)
        new_insights += generator.generate_connections(memories)
        self.insights.extend(new_insights)
        if verbose:
            logger.info(f"Generated {len(new_insights)} insights.")

        return new_patterns, new_insights

    def _build_session_and_persist(
        self,
        conn: sqlite3.Connection,
        memories: List[Dict[str, Any]],
        new_patterns: List[Pattern],
        new_insights: List[Insight],
        session_id: str,
        started_at: str,
        top_domains: List[str],
        dominant_emotion: Optional[str],
        narrative: Optional[str],
        hours: int,
        verbose: bool,
    ) -> "DreamSession":
        """Construct a DreamSession record, append it to the log, and persist it.

        Returns the created :class:`DreamSession`.
        """
        ended_at = _now_str()
        session = DreamSession(
            id=session_id,
            started_at=started_at,
            ended_at=ended_at,
            hours=hours,
            memories_processed=len(memories),
            patterns_found=len(new_patterns),
            insights_generated=len(new_insights),
            top_domains=top_domains,
            dominant_emotion=dominant_emotion,
            narrative=narrative,
            bot_name=self.bot_name,
        )
        self.dream_log.append(session)
        if not self.dry_run:
            self._persist_run(
                conn, new_insights, new_patterns, session, narrative, verbose
            )
        return session

    def _build_run_summary(
        self,
        memories: List[Dict[str, Any]],
        new_patterns: List[Pattern],
        new_insights: List[Insight],
        top_domains: List[str],
        dominant_emotion: Optional[str],
        hours: int,
        verbose: bool,
    ) -> str:
        """Build the human-readable consolidation summary string."""
        summary = (
            f"Consolidated {len(memories)} memories over {hours}h. "
            f"Found {len(new_patterns)} patterns, {len(new_insights)} insights. "
            f"Top domains: {', '.join(top_domains)}. "
            f"Dominant emotion: {dominant_emotion or 'neutral'}."
        )
        if self.dry_run:
            summary = "[DRY RUN] " + summary
        if verbose:
            logger.info(summary)
        return summary

    def run(self, hours: int = DEFAULT_HOURS, verbose: bool = False) -> Dict[str, Any]:
        """
        Run a full dream consolidation cycle.

        This orchestrates the entire consolidation pipeline:
          1. Load memories from database
          2. (Optional) Blend VSA dream vector from embeddings
          3. Detect patterns using PatternDetector
          4. Generate insights using InsightGenerator
          5. Calculate top domains and dominant emotion
          6. (Optional) Generate LLM dream narrative
          7. Persist to database and JSON files
          8. (Optional) Sync to LadybugDB
          9. (Optional) Run Darwinian memory consolidation

        Args:
            hours: Lookback window in hours (default: from env or 24)
            verbose: If True, log progress messages

        Returns:
            Dict with: memories_in, patterns, insights, session_id,
                       summary, top_domains, dominant_emotion, narrative,
                       vsa_available, insight_details, pattern_details,
                       dry_run, darwinism
        """
        if not self.db_path.exists():
            summary = f"Database not found: {self.db_path}"
            if self.dry_run:
                summary = "[DRY RUN] " + summary
            return {
                "memories_in": 0,
                "patterns": 0,
                "insights": 0,
                "summary": summary,
                "dry_run": self.dry_run,
            }

        session_id = hashlib.sha256(f"{self.bot_name}{_utcnow()}".encode()).hexdigest()[
            :12
        ]
        started_at = _now_str()

        conn = open_connection(self.db_path)
        try:
            ensure_tables(conn)

            # 1. Load memories from both table schemas
            memories = self._load_memories_from_conn(conn, hours, verbose)
            if not memories:
                return {
                    "memories_in": 0,
                    "patterns": 0,
                    "insights": 0,
                    "summary": "No memories to consolidate.",
                    "dry_run": self.dry_run,
                }

            # 2. VSA dream vector (optional, requires numpy)
            # NOTE: dream_vector is computed for future use (pattern anchoring, etc.)
            _dream_vector = self._blend_vsa_vector(memories, verbose)

            # 3–4. Pattern detection + insight generation
            new_patterns, new_insights = self._detect_patterns_and_insights(
                memories, verbose
            )

            ner_backfill = self._backfill_ner_memories(conn, memories, verbose)

            entity_patterns = self._detect_entity_cross_memory_patterns(conn, hours)
            if entity_patterns:
                new_patterns.extend(entity_patterns)
                self.patterns.extend(entity_patterns)

            # 5. Top domains / dominant emotion
            top_domains = self._compute_top_domains(memories)
            dominant_emotion = self._compute_dominant_emotion(memories)

            # 6. Dream narrative (optional LLM)
            narrative = None
            if not self.dry_run:
                theme = top_domains[0] if top_domains else "memory"
                narrative = generate_dream_narrative(memories, theme)
                if narrative and verbose:
                    logger.info("Dream narrative generated.")

            # 7–8. Build session record and persist
            self._build_session_and_persist(
                conn,
                memories,
                new_patterns,
                new_insights,
                session_id,
                started_at,
                top_domains,
                dominant_emotion,
                narrative,
                hours,
                verbose,
            )

            # 9. Darwinian selection — merge near-duplicate memories
            darwin_stats = {"clusters_found": 0, "ghosted": 0}
            if not self.dry_run:
                darwin_stats = self._run_darwinism(verbose)

            # 10. Summary
            summary = self._build_run_summary(
                memories,
                new_patterns,
                new_insights,
                top_domains,
                dominant_emotion,
                hours,
                verbose,
            )

            return self._build_run_result(
                session_id,
                memories,
                new_patterns,
                new_insights,
                top_domains,
                dominant_emotion,
                narrative,
                darwin_stats,
                summary,
            ) | {"ner_backfill": ner_backfill}
        finally:
            conn.close()

    # ── Query helpers ─────────────────────────────────────────────────────────

    def last_runs(self, limit: int = 5) -> List[Dict]:
        """Return last N consolidation sessions."""
        if not self.db_path.exists():
            return []
        conn = open_connection(self.db_path)
        try:
            ensure_tables(conn)
            rows = conn.execute(
                """
                SELECT * FROM nima_dream_runs
                ORDER BY started_at DESC LIMIT ?
            """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def recent_insights(self, hours: int = 48, limit: int = 20) -> List[Dict]:
        """Return recently generated insights ordered by importance."""
        if not self.db_path.exists():
            return []
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        conn = open_connection(self.db_path)
        try:
            ensure_tables(conn)
            rows = conn.execute(
                """
                SELECT * FROM nima_insights
                WHERE timestamp >= ?
                ORDER BY importance DESC, confidence DESC
                LIMIT ?
            """,
                (since, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def active_patterns(self, min_strength: float = 0.4, limit: int = 20) -> List[Dict]:
        """Return patterns above a strength threshold."""
        if not self.db_path.exists():
            return []
        conn = open_connection(self.db_path)
        try:
            ensure_tables(conn)
            rows = conn.execute(
                """
                SELECT * FROM nima_patterns
                WHERE strength >= ?
                ORDER BY strength DESC, occurrences DESC
                LIMIT ?
            """,
                (min_strength, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def today_journal(self) -> Optional[str]:
        """Return today's dream journal markdown, if it exists."""
        date_str = datetime.now().strftime("%Y-%m-%d")
        filepath = self._dreams_dir / f"{date_str}.md"
        return filepath.read_text() if filepath.exists() else None
