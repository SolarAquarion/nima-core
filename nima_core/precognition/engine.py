"""
NIMA Precognition — Proposal #4: Precognitive Memory Injection
==============================================================
# EMBEDDING STANDARD: Use nima_core.embeddings — see docs/EMBEDDING_STANDARD.md

Mine temporal patterns from memory, generate predictions via LLM,
and inject the most relevant precognitions into agent prompts.

v2.0: Uses unified SQLite (nima.db) instead of legacy split stores or
LadybugDB Cypher.

Usage:
    from nima_core.precognition import NimaPrecognition

    pc = NimaPrecognition()

    # Mine patterns and generate predictions (run daily/weekly)
    pc.run_mining_cycle()

    # Inject relevant precognitions into a task prompt
    enriched_prompt = pc.inject("Write a research summary on neural oscillations")
    print(enriched_prompt)
"""

from __future__ import annotations

import os
import json
import logging
import sqlite3
import hashlib
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, cast

from nima_core.config import NIMA_DB_PATH
from nima_core.llm_config import resolve_llm_config
from nima_core.storage.unified_db import get_memories_by_entity, get_unified_conn

try:
    from .context_generator import ContextGenerator
    from .circuit_breaker import CircuitBreaker
except ImportError:
    from nima_core.precognition.context_generator import ContextGenerator
    from nima_core.precognition.circuit_breaker import CircuitBreaker

logger = logging.getLogger(__name__)


def _default_nima_db() -> Path:
    """Return the configured unified NIMA database path."""
    return Path(NIMA_DB_PATH).expanduser()


class NimaPrecognition:
    """
    Mine temporal patterns from SQLite memory and generate predictions.
    Predictions are stored locally and injected into agent prompts.

    Reads and writes to the unified ``nima.db`` SQLite database.
    No legacy split-DB or LadybugDB/Cypher dependency.
    """

    DEFAULT_PRECOG_DB = str(NIMA_DB_PATH)

    def __init__(
        self,
        db_path: Optional[str] = None,
        precog_db_path: Optional[str] = None,
        llm_base_url: Optional[str] = None,
        llm_api_key: Optional[str] = None,
        llm_model: Optional[str] = None,
        voyage_api_key: Optional[str] = None,
        lookback_days: int = 30,
        min_memory_count: int = 25,
        min_pattern_count: int = 2,
        min_pattern_frequency: int = 3,
        min_pattern_confidence: float = 0.35,
        min_prediction_confidence: float = 0.6,
        min_predictions_to_store: int = 1,
    ):
        if db_path is not None:
            self.db_path: Optional[Path] = Path(db_path).expanduser()
        else:
            self.db_path = _default_nima_db()

        self.precog_db_path = Path(
            precog_db_path or self.DEFAULT_PRECOG_DB
        ).expanduser()
        llm_config = resolve_llm_config(
            api_key=llm_api_key, model=llm_model, base_url=llm_base_url
        )
        self.llm_base_url = llm_config.base_url
        self.llm_api_key = llm_config.api_key
        self.llm_model = llm_config.model
        self.voyage_api_key = voyage_api_key or os.environ.get(
            "VOYAGE_API_KEY", ""
        )  # kept for compat, unused
        self.lookback_days = lookback_days
        self.min_memory_count = max(1, int(min_memory_count))
        self.min_pattern_count = max(1, int(min_pattern_count))
        self.min_pattern_frequency = max(1, int(min_pattern_frequency))
        self.min_pattern_confidence = float(min_pattern_confidence)
        self.min_prediction_confidence = float(min_prediction_confidence)
        self.min_predictions_to_store = max(1, int(min_predictions_to_store))
        self._conn: Optional[sqlite3.Connection] = None
        # Lazy initialization - no eager DB connection
        self._context_gen: Optional[ContextGenerator] = None
        # Circuit breaker for DB operations
        self._db_breaker = CircuitBreaker(
            name="precognition_db",
            failure_threshold=3,
            recovery_timeout=30.0,
        )

    # ── Context manager / cleanup ─────────────────────────────────────────────

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception as e:
                logger.warning("Failed to close NimaPrecognition connection: %s", e)
            finally:
                self._conn = None

    def __del__(self) -> None:
        self.close()

    def __enter__(self) -> "NimaPrecognition":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    # ── Precognitions store (SQLite) ──────────────────────────────────────────

    def _get_conn(self) -> sqlite3.Connection:
        """Lazily initialise the precognitions SQLite connection."""
        if self._conn is None:
            self.precog_db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = cast(sqlite3.Connection, get_unified_conn(self.precog_db_path))
            self._conn = conn
            conn.execute("""
                CREATE TABLE IF NOT EXISTS precognitions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    what TEXT NOT NULL,
                    who TEXT,
                    when_predicted TEXT,
                    confidence REAL DEFAULT 0.5,
                    predicted_affect TEXT,
                    source_pattern TEXT,
                    pattern_hash TEXT,
                    status TEXT DEFAULT 'pending',
                    matched_memory_id INTEGER,
                    similarity_score REAL,
                    generated_at TEXT,
                    expires_at TEXT,
                    embedding BLOB
                )
            """)
            conn.commit()
        return cast(sqlite3.Connection, self._conn)

    # ── Memory source (reads from unified nima.db) ───────────────────────────

    def _open_source(self) -> Optional[sqlite3.Connection]:
        """Open a connection to the unified source memory database."""
        if self.db_path is None:
            return None
        conn = get_unified_conn(self.db_path)
        if hasattr(conn, "row_factory"):
            conn.row_factory = sqlite3.Row
        return conn

    # ── Readiness check ───────────────────────────────────────────────────────

    def assess_readiness(self) -> Dict[str, Any]:
        """Check whether enough memory history exists to mine patterns."""
        report: Dict[str, Any] = {
            "ready": False,
            "reason": "unknown",
            "memory_count": 0,
            "lookback_days": self.lookback_days,
        }

        src = self._open_source()
        if src is None:
            report["reason"] = "memory database unavailable"
            return report

        cutoff_ms = int(
            (datetime.now() - timedelta(days=self.lookback_days)).timestamp() * 1000
        )
        try:
            row = src.execute(
                "SELECT COUNT(*) FROM memory_nodes WHERE is_ghost = 0 AND timestamp >= ?",
                (cutoff_ms,),
            ).fetchone()
            memory_count = int(row[0]) if row else 0
        except Exception as e:
            logger.error("Precognition readiness query failed: %s", e)
            report["reason"] = "readiness query failed"
            return report
        finally:
            src.close()

        report["memory_count"] = memory_count
        if memory_count < self.min_memory_count:
            report["reason"] = (
                f"insufficient recent memory history ({memory_count}/{self.min_memory_count})"
            )
            return report

        report["ready"] = True
        report["reason"] = "ok"
        return report

    # ── Pattern Mining ────────────────────────────────────────────────────────

    def mine_patterns(self) -> List[Dict]:
        """Mine recurring temporal patterns from the memory database."""
        src = self._open_source()
        if src is None:
            logger.warning("Memory database not available — pattern mining skipped")
            return []

        cutoff_ms = int(
            (datetime.now() - timedelta(days=self.lookback_days)).timestamp() * 1000
        )

        try:
            rows = src.execute(
                """
                SELECT
                    mn.id,
                    mn.timestamp,
                    mn.who,
                    mn.text,
                    mn.summary,
                    mn.themes,
                    mk.topic,
                    COALESCE(GROUP_CONCAT(DISTINCT e.name), '') AS entity_names
                FROM memory_nodes mn
                LEFT JOIN memory_kernels mk ON mk.memory_id = mn.id
                LEFT JOIN memory_entities me ON me.memory_id = mn.id
                LEFT JOIN entities e ON e.id = me.entity_id
                WHERE mn.is_ghost = 0
                  AND mn.timestamp >= ?
                  AND mn.layer IN ('input', 'contemplation', 'output', 'episodic', 'semantic')
                GROUP BY mn.id, mn.timestamp, mn.who, mn.text, mn.summary, mn.themes, mk.topic
                ORDER BY mn.timestamp ASC
                """,
                (cutoff_ms,),
            ).fetchall()
        except Exception as e:
            logger.error("Pattern mining query failed: %s", e)
            return []
        finally:
            src.close()

        time_buckets: Dict[str, List] = defaultdict(list)
        for row in rows:
            ts_ms = row[1]
            who = row[2]
            text = row[3]
            summary = row[4]
            themes = row[5]
            topic = row[6]
            entities_csv = row[7]
            try:
                dt = datetime.fromtimestamp(float(ts_ms) / 1000)
                bucket = f"{dt.strftime('%A')}_{dt.hour:02d}"
                time_buckets[bucket].append(
                    {
                        "who": who,
                        "text": text,
                        "summary": summary,
                        "themes": themes,
                        "topic": topic,
                        "entities": [
                            ent.strip()
                            for ent in str(entities_csv or "").split(",")
                            if ent.strip()
                        ],
                    }
                )
            except Exception:
                continue

        patterns = []
        for bucket, mems in time_buckets.items():
            if len(mems) < 3:
                continue

            who_counts: Dict[str, int] = defaultdict(int)
            theme_counts: Dict[str, int] = defaultdict(int)
            entity_counts: Dict[str, int] = defaultdict(int)
            for m in mems:
                if m["who"] and m["who"] not in ("self", "unknown", ""):
                    who_counts[m["who"]] += 1
                if m.get("topic"):
                    theme_counts[str(m["topic"])] += 1
                if m.get("themes"):
                    try:
                        tl = (
                            json.loads(m["themes"])
                            if isinstance(m["themes"], str)
                            else m["themes"]
                        )
                        if isinstance(tl, list):
                            for t in tl:
                                theme_counts[t] += 1
                    except Exception:
                        pass
                for entity_name in m.get("entities", []):
                    entity_counts[entity_name] += 1

            top_who = sorted(who_counts.items(), key=lambda x: x[1], reverse=True)[:2]
            top_themes = sorted(theme_counts.items(), key=lambda x: x[1], reverse=True)[
                :5
            ]
            top_entities = sorted(
                entity_counts.items(), key=lambda x: x[1], reverse=True
            )[:5]
            if top_who or top_themes or top_entities:
                patterns.append(
                    {
                        "bucket": bucket,
                        "frequency": len(mems),
                        "common_who": [w[0] for w in top_who],
                        "common_themes": [t[0] for t in top_themes],
                        "common_entities": [e[0] for e in top_entities],
                        "sample_memories": [
                            (m["summary"] or m["text"] or "")[:100] for m in mems[:3]
                        ],
                        "confidence": min(len(mems) / 10, 1.0),
                    }
                )

        patterns.extend(self.mine_entity_patterns())

        logger.info(
            "Mined %d patterns from %d time buckets", len(patterns), len(time_buckets)
        )
        return patterns

    def mine_entity_patterns(self, min_occurrences: int = 2) -> List[Dict[str, Any]]:
        src = self._open_source()
        if src is None:
            return []

        cutoff_ms = int(
            (datetime.now() - timedelta(days=self.lookback_days)).timestamp() * 1000
        )

        patterns: List[Dict[str, Any]] = []
        try:
            people = src.execute(
                """
                SELECT e.name, COUNT(DISTINCT me.memory_id) AS mention_count
                FROM entities e
                JOIN memory_entities me ON me.entity_id = e.id
                JOIN memory_nodes mn ON mn.id = me.memory_id
                WHERE e.type = 'Person'
                  AND mn.is_ghost = 0
                  AND mn.timestamp >= ?
                GROUP BY e.name
                HAVING mention_count >= ?
                ORDER BY mention_count DESC
                LIMIT 30
                """,
                (cutoff_ms, min_occurrences),
            ).fetchall()

            for person_name, mention_count in people:
                person_memories = get_memories_by_entity(
                    src,
                    entity_name=str(person_name),
                    entity_type="Person",
                    limit=250,
                )
                if len(person_memories) < min_occurrences:
                    continue

                related_entities = src.execute(
                    """
                    SELECT e2.name, e2.type, COUNT(*) AS co_mentions
                    FROM entities ep
                    JOIN memory_entities mep ON mep.entity_id = ep.id
                    JOIN memory_entities me2 ON me2.memory_id = mep.memory_id
                    JOIN entities e2 ON e2.id = me2.entity_id
                    JOIN memory_nodes mn ON mn.id = mep.memory_id
                    WHERE ep.name = ?
                      AND ep.type = 'Person'
                      AND e2.id != ep.id
                      AND mn.is_ghost = 0
                      AND mn.timestamp >= ?
                    GROUP BY e2.name, e2.type
                    ORDER BY co_mentions DESC
                    LIMIT 5
                    """,
                    (person_name, cutoff_ms),
                ).fetchall()

                relation_rows = src.execute(
                    """
                    SELECT te.name, kr.relation,
                           SUM(COALESCE(kr.occurrence_count, 1)) AS occurrences
                    FROM knowledge_relations kr
                    JOIN entities se ON se.id = kr.source_entity_id
                    JOIN entities te ON te.id = kr.target_entity_id
                    WHERE se.name = ?
                    GROUP BY te.name, kr.relation
                    ORDER BY occurrences DESC, MAX(kr.confidence) DESC
                    LIMIT 5
                    """,
                    (person_name,),
                ).fetchall()

                bugfix_hits = 0
                for memory in person_memories:
                    signal_text = str(
                        memory.get("core_fact") or memory.get("text") or ""
                    ).lower()
                    if any(
                        token in signal_text
                        for token in ("fix", "fixed", "bug", "patch", "issue")
                    ):
                        bugfix_hits += 1

                top_related = related_entities[0] if related_entities else None
                top_relation = relation_rows[0] if relation_rows else None

                if top_related and bugfix_hits >= min_occurrences:
                    pattern_phrase = (
                        f"{person_name} often fixes bugs in {top_related[0]}"
                    )
                elif top_relation:
                    relation_phrase = str(top_relation[1]).lower().replace("_", " ")
                    pattern_phrase = (
                        f"{person_name} often {relation_phrase} {top_relation[0]}"
                    )
                else:
                    continue

                patterns.append(
                    {
                        "bucket": "entity_graph",
                        "frequency": int(mention_count),
                        "common_who": [str(person_name)],
                        "common_themes": [],
                        "common_entities": [
                            str(r[0]) for r in related_entities if r and r[0]
                        ],
                        "sample_memories": [
                            str(memory.get("core_fact") or memory.get("text") or "")[
                                :100
                            ]
                            for memory in person_memories[:3]
                        ],
                        "pattern": pattern_phrase,
                        "confidence": min(
                            1.0,
                            max(
                                float(mention_count) / 8.0,
                                float(bugfix_hits) / 5.0,
                            ),
                        ),
                    }
                )
        except Exception as exc:
            logger.warning("Entity pattern mining failed: %s", exc)
            return []
        finally:
            src.close()

        return patterns

    # ── Pattern / prediction filtering ───────────────────────────────────────

    def filter_useful_patterns(self, patterns: List[Dict]) -> List[Dict]:
        return [
            p
            for p in patterns
            if float(p.get("confidence", 0.0) or 0.0) >= self.min_pattern_confidence
            and int(p.get("frequency", 0) or 0) >= self.min_pattern_frequency
        ]

    def filter_useful_precognitions(self, precognitions: List[Dict]) -> List[Dict]:
        useful = []
        for p in precognitions:
            what = str(p.get("what", "") or "").strip()
            confidence = float(p.get("confidence", 0.0) or 0.0)
            if not what or confidence < self.min_prediction_confidence:
                continue
            useful.append({**p, "what": what, "confidence": confidence})
        return useful

    # ── LLM Prediction Generation ─────────────────────────────────────────────

    def generate_precognitions(self, patterns: List[Dict]) -> List[Dict]:
        """Call LLM to generate predictions from mined patterns."""
        if not patterns:
            return []

        top = sorted(patterns, key=lambda x: x["frequency"], reverse=True)[:10]
        prompt = (
            "Based on these recurring patterns, generate specific predictions for the "
            "next 7 days.\n\nPatterns:\n"
            + json.dumps(top, indent=2)
            + "\n\nReturn ONLY a JSON array. Each item must have:\n"
            "  what (str), who (str|null), when_predicted (ISO timestamp),\n"
            "  confidence (0-1 float), predicted_affect (dict of Panksepp affects),\n"
            "  source_pattern (str describing the pattern).\n"
            "Only predict neutral or positive events. Timestamps within 7 days."
        )

        try:
            from nima_core.llm_client import llm_complete

            content = llm_complete(
                prompt, max_tokens=1000, timeout=60, model=self.llm_model
            )
            if not content:
                logger.error("LLM unavailable — cannot generate precognitions")
                return []
            if "```json" in content:
                content = content.split("```json")[1].split("```")[0].strip()
            elif "```" in content:
                content = content.split("```")[1].split("```")[0].strip()
            result = json.loads(content)
            if isinstance(result, dict):
                for key in ("predictions", "precognitions", "results"):
                    if key in result:
                        result = result[key]
                        break
            return result if isinstance(result, list) else []
        except ImportError:
            logger.error("llm_client not available")
            return []
        except Exception as e:
            logger.error("LLM precognition generation failed: %s", e)
            return []

    # ── Storage ───────────────────────────────────────────────────────────────

    def _generate_embedding(self, text: str) -> Optional[bytes]:
        """Generate embedding for semantic matching via the configured embedding provider."""
        try:
            from nima_core.embeddings import embed_to_bytes

            return embed_to_bytes(text)
        except Exception as exc:
            logger.warning("Embedding failed: %s", exc)
            return None

    def store_precognitions(self, precognitions: List[Dict]) -> int:
        """Store predictions in SQLite, deduplicating by content hash."""
        conn = self._get_conn()
        stored = 0
        now = datetime.now().isoformat()
        expires = (datetime.now() + timedelta(days=7)).isoformat()

        for p in precognitions:
            what = str(p.get("what", ""))
            if not what:
                continue

            h = hashlib.sha256(what.encode()).hexdigest()[:16]
            exists = conn.execute(
                "SELECT id FROM precognitions WHERE pattern_hash = ?", (h,)
            ).fetchone()
            if exists:
                continue

            emb = self._generate_embedding(what)
            conn.execute(
                """INSERT INTO precognitions
                   (what, who, when_predicted, confidence, predicted_affect,
                    source_pattern, pattern_hash, generated_at, expires_at, embedding)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    what,
                    p.get("who"),
                    p.get("when_predicted"),
                    float(p.get("confidence", 0.5)),
                    json.dumps(p.get("predicted_affect", {})),
                    p.get("source_pattern", ""),
                    h,
                    now,
                    expires,
                    emb,
                ),
            )
            stored += 1

        conn.commit()
        logger.info("Stored %d new precognitions", stored)
        return stored

    # ── Injection ─────────────────────────────────────────────────────────────

    def get_relevant(self, task: str, top_k: int = 3) -> List[Dict]:
        """Retrieve precognitions most relevant to the given task string."""
        conn = self._get_conn()
        now = datetime.now().isoformat()
        rows = conn.execute(
            """SELECT id, what, who, confidence, predicted_affect, source_pattern
               FROM precognitions
               WHERE status = 'pending' AND (expires_at IS NULL OR expires_at > ?)
               ORDER BY confidence DESC LIMIT 20""",
            (now,),
        ).fetchall()

        if not rows:
            return []

        task_words = set(task.lower().split())
        scored = []
        for row in rows:
            rid, what, who, conf, affect, pattern = row
            what_words = set(what.lower().split())
            overlap = len(task_words & what_words) / max(len(task_words), 1)
            score = 0.5 * conf + 0.5 * overlap
            scored.append(
                (score, {"id": rid, "what": what, "who": who, "confidence": conf})
            )

        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:top_k]]

    def inject(self, task: str, top_k: int = 3) -> str:
        """Inject relevant precognitions into a task prompt."""
        relevant = self.get_relevant(task, top_k=top_k)

        if self._context_gen is None:
            self._context_gen = ContextGenerator()

        return self._context_gen.inject(task, relevant, top_k)

    # ── Full Cycle ────────────────────────────────────────────────────────────

    def run_mining_cycle(self) -> Dict[str, Any]:
        """Full pipeline: mine patterns → generate predictions → store."""
        readiness = self.assess_readiness()
        if not readiness.get("ready"):
            return {
                "status": "no_signal",
                "reason": readiness.get("reason", "not ready"),
                "memory_count": readiness.get("memory_count", 0),
                "patterns": 0,
                "useful_patterns": 0,
                "generated": 0,
                "useful_predictions": 0,
                "stored": 0,
            }

        patterns = self.mine_patterns()
        useful_patterns = self.filter_useful_patterns(patterns)
        if len(useful_patterns) < self.min_pattern_count:
            return {
                "status": "no_signal",
                "reason": (
                    f"not enough recurring patterns "
                    f"({len(useful_patterns)}/{self.min_pattern_count})"
                ),
                "memory_count": readiness.get("memory_count", 0),
                "patterns": len(patterns),
                "useful_patterns": len(useful_patterns),
                "generated": 0,
                "useful_predictions": 0,
                "stored": 0,
            }

        precogs = self.generate_precognitions(useful_patterns)
        useful_precogs = self.filter_useful_precognitions(precogs)
        if len(useful_precogs) < self.min_predictions_to_store:
            return {
                "status": "no_signal",
                "reason": (
                    f"no actionable precognitions above confidence threshold "
                    f"({len(useful_precogs)}/{self.min_predictions_to_store})"
                ),
                "memory_count": readiness.get("memory_count", 0),
                "patterns": len(patterns),
                "useful_patterns": len(useful_patterns),
                "generated": len(precogs),
                "useful_predictions": len(useful_precogs),
                "stored": 0,
            }

        stored = self.store_precognitions(useful_precogs)
        return {
            "status": "ok",
            "reason": "ok",
            "memory_count": readiness.get("memory_count", 0),
            "patterns": len(patterns),
            "useful_patterns": len(useful_patterns),
            "generated": len(precogs),
            "useful_predictions": len(useful_precogs),
            "stored": stored,
        }

    def cleanup_expired(self) -> int:
        """Mark expired predictions as expired."""
        conn = self._get_conn()
        now = datetime.now().isoformat()
        c = conn.execute(
            "UPDATE precognitions SET status = 'expired'"
            " WHERE expires_at < ? AND status = 'pending'",
            (now,),
        )
        conn.commit()
        return c.rowcount


def mine(**kwargs: Any) -> Dict[str, Any]:
    """Run the precognition mining cycle for cron-style callers."""
    with NimaPrecognition(**kwargs) as pc:
        return pc.run_mining_cycle()


__all__ = ["NimaPrecognition", "mine"]


# ── CLI ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.WARNING)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "mine"
    if cmd == "mine":
        result = mine()
        print(json.dumps(result, indent=2))
    elif cmd == "status":
        pc = NimaPrecognition()
        readiness = pc.assess_readiness()
        conn = pc._get_conn()
        total = conn.execute("SELECT COUNT(*) FROM precognitions").fetchone()[0]
        active = conn.execute(
            "SELECT COUNT(*) FROM precognitions WHERE status IN ('active','pending')"
        ).fetchone()[0]
        print(
            f"Precognitions: {total} total, {active} active/pending | "
            f"readiness: {readiness.get('reason')} | "
            f"recent memories: {readiness.get('memory_count', 0)}"
        )
        rows = conn.execute(
            "SELECT what, confidence, status FROM precognitions ORDER BY rowid DESC LIMIT 5"
        ).fetchall()
        for r in rows:
            print(f"  [{r[2]}] {r[0][:70]} ({r[1]:.0%})")
    elif cmd == "cleanup":
        pc = NimaPrecognition()
        n = pc.cleanup_expired()
        print(f"Expired {n} precognitions.")
    else:
        print("Usage: python3 -m nima_core.precognition [mine|status|cleanup]")
        sys.exit(1)
