#!/usr/bin/env python3
"""Pattern Miner - Extracts temporal patterns from memory (DB reads only).

This module handles pattern extraction from the unified memory database.
It performs NO writes and has NO side effects - pure data extraction.

Usage:
    from nima_core.precognition.miner import PatternMiner

    miner = PatternMiner(db_path="~/.nima/memory/nima.db", lookback_days=30)
    patterns = miner.mine_patterns()
    entity_patterns = miner.mine_entity_patterns(min_occurrences=2)
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.storage.unified_db import get_memories_by_entity, get_unified_conn

logger = logging.getLogger(__name__)


class PatternMiner:
    """Mines temporal and entity patterns from memory.

    Pure extraction - reads from DB, returns patterns, no mutations.
    """

    def __init__(
        self,
        db_path: Path,
        lookback_days: int = 30,
    ):
        self.db_path = db_path
        self.lookback_days = lookback_days

    def _open_source(self) -> Optional[Any]:
        """Open a connection to the unified source memory database."""
        if self.db_path is None:
            return None
        # get_unified_conn() may return a sqlean.dbapi2 connection wrapper.
        # Forcing sqlite3.Row is incompatible there and breaks readiness/mining.
        conn = get_unified_conn(self.db_path)
        return conn

    def assess_readiness(self, min_memory_count: int = 25) -> Dict[str, Any]:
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
        if memory_count < min_memory_count:
            report["reason"] = (
                f"insufficient recent memory history ({memory_count}/{min_memory_count})"
            )
            return report

        report["ready"] = True
        report["reason"] = "ok"
        return report

    def mine_patterns(self) -> List[Dict[str, Any]]:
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
                    COALESCE(GROUP_CONCAT(DISTINCT e.name), '') AS entity_names,
                    COALESCE(mn.uncertainty, 0.5) AS uncertainty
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

        return self._analyze_temporal_patterns(rows)

    def _analyze_temporal_patterns(self, rows: List[Any]) -> List[Dict[str, Any]]:
        """Analyze temporal buckets and extract patterns."""
        time_buckets: Dict[str, List] = defaultdict(list)
        for row in rows:
            ts_ms = row[1]
            who = row[2]
            text = row[3]
            summary = row[4]
            themes = row[5]
            topic = row[6]
            entities_csv = row[7]
            uncertainty = row[8] if len(row) > 8 else 0.5
            try:
                dt = datetime.fromtimestamp(float(ts_ms) / 1000)
                bucket = f"{dt.strftime('%A')}_{dt.hour:02d}"
                time_buckets[bucket].append(
                    {
                        "who": who,
                        "text": text,
                        "summary": summary,
                        "uncertainty": float(uncertainty),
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
                        "confidence": min(len(mems) / 10, 1.0) * (
                            1.0 - sum(m.get("uncertainty", 0.5) for m in mems) / len(mems)
                        ),
                    }
                )

        logger.info(
            "Mined %d patterns from %d time buckets", len(patterns), len(time_buckets)
        )
        return patterns

    def mine_entity_patterns(self, min_occurrences: int = 2) -> List[Dict[str, Any]]:
        """Mine patterns from entity relationships and knowledge graph."""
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

                pattern = self._build_entity_pattern(
                    src, person_name, mention_count, person_memories, cutoff_ms
                )
                if pattern:
                    patterns.append(pattern)

        except Exception as exc:
            logger.warning("Entity pattern mining failed: %s", exc)
            return []
        finally:
            src.close()

        return patterns

    def _build_entity_pattern(
        self,
        src: Any,
        person_name: str,
        mention_count: int,
        person_memories: List[Dict],
        cutoff_ms: int,
    ) -> Optional[Dict[str, Any]]:
        """Build a single entity pattern from person data."""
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

        if top_related and bugfix_hits >= 2:
            pattern_phrase = f"{person_name} often fixes bugs in {top_related[0]}"
        elif top_relation:
            relation_phrase = str(top_relation[1]).lower().replace("_", " ")
            pattern_phrase = f"{person_name} often {relation_phrase} {top_relation[0]}"
        else:
            return None

        return {
            "bucket": "entity_graph",
            "frequency": int(mention_count),
            "common_who": [str(person_name)],
            "common_themes": [],
            "common_entities": [str(r[0]) for r in related_entities if r and r[0]],
            "sample_memories": [
                str(memory.get("core_fact") or memory.get("text") or "")[:100]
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


__all__ = ["PatternMiner"]
