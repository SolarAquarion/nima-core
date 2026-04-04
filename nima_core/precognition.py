"""
NIMA Precognition — Proposal #4: Precognitive Memory Injection
==============================================================
# EMBEDDING STANDARD: Use nima_core.embeddings — see docs/EMBEDDING_STANDARD.md

Mine temporal patterns from memory, generate predictions via LLM,
and inject the most relevant precognitions into agent prompts.

v2.0: Rewritten to use unified SQLite (nima.db / graph.sqlite) instead of
LadybugDB Cypher. Compatible with both backends.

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

import json
import logging
import sqlite3
import hashlib
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.config import NIMA_DB_PATH, VOYAGE_API_KEY
from nima_core.llm_config import resolve_llm_config

logger = logging.getLogger(__name__)

def _default_nima_db() -> Path:
    """Resolve the active SQLite DB path from config."""
    return NIMA_DB_PATH


class NimaPrecognition:
    """
    Mine temporal patterns from SQLite memory and generate predictions.
    Predictions are stored locally and injected into agent prompts.

    Reads from unified nima.db (or graph.sqlite) using standard sqlite3.
    No LadybugDB / Cypher dependency.
    """

    DEFAULT_PRECOG_DB = "~/.nima/memory/precognitions.sqlite"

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
        # Resolve SQLite source DB (nima.db or graph.sqlite)
        if db_path is not None:
            self.db_path: Optional[Path] = Path(db_path).expanduser()
        else:
            candidate = _default_nima_db()
            self.db_path = candidate if candidate.exists() else None

        self.precog_db_path = Path(
            precog_db_path or self.DEFAULT_PRECOG_DB
        ).expanduser()
        llm_config = resolve_llm_config(
            api_key=llm_api_key, model=llm_model, base_url=llm_base_url
        )
        self.llm_base_url = llm_config.base_url
        self.llm_api_key = llm_config.api_key
        self.llm_model = llm_config.model
        self.voyage_api_key = voyage_api_key or VOYAGE_API_KEY  # kept for compat, unused
        self.lookback_days = lookback_days
        self.min_memory_count = max(1, int(min_memory_count))
        self.min_pattern_count = max(1, int(min_pattern_count))
        self.min_pattern_frequency = max(1, int(min_pattern_frequency))
        self.min_pattern_confidence = float(min_pattern_confidence)
        self.min_prediction_confidence = float(min_prediction_confidence)
        self.min_predictions_to_store = max(1, int(min_predictions_to_store))
        self._conn: Optional[sqlite3.Connection] = None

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
            self._conn = sqlite3.connect(str(self.precog_db_path))
            self._conn.execute("""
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
            self._conn.commit()
        return self._conn

    # ── Memory source (reads from nima.db or graph.sqlite) ───────────────────

    def _open_source(self) -> Optional[sqlite3.Connection]:
        """Open a read-only connection to the source memory database."""
        if self.db_path is None or not self.db_path.exists():
            return None
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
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
                SELECT timestamp, who, text, summary, themes, COALESCE(uncertainty, 0.5) as uncertainty
                FROM memory_nodes
                WHERE is_ghost = 0
                  AND timestamp >= ?
                  AND layer IN ('input', 'contemplation', 'output', 'episodic', 'semantic')
                ORDER BY timestamp ASC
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
            ts_ms = row[0]
            who = row[1]
            text = row[2]
            summary = row[3]
            themes = row[4]
            unc = float(row[5]) if row[5] is not None else 0.5
            try:
                dt = datetime.fromtimestamp(float(ts_ms) / 1000)
                bucket = f"{dt.strftime('%A')}_{dt.hour:02d}"
                time_buckets[bucket].append(
                    {"who": who, "text": text, "summary": summary, "themes": themes, "uncertainty": unc}
                )
            except Exception:
                continue

        patterns = []
        for bucket, mems in time_buckets.items():
            if len(mems) < 3:
                continue

            who_counts: Dict[str, int] = defaultdict(int)
            theme_counts: Dict[str, int] = defaultdict(int)
            for m in mems:
                if m["who"] and m["who"] not in ("self", "unknown", ""):
                    who_counts[m["who"]] += 1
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

            top_who = sorted(who_counts.items(), key=lambda x: x[1], reverse=True)[:2]
            top_themes = sorted(
                theme_counts.items(), key=lambda x: x[1], reverse=True
            )[:5]
            if top_who or top_themes:
                # Weight confidence by mean certainty of source memories
                mean_certainty = sum(1.0 - m.get("uncertainty", 0.5) for m in mems) / max(len(mems), 1)
                patterns.append(
                    {
                        "bucket": bucket,
                        "frequency": len(mems),
                        "common_who": [w[0] for w in top_who],
                        "common_themes": [t[0] for t in top_themes],
                        "sample_memories": [
                            (m["summary"] or m["text"] or "")[:100] for m in mems[:3]
                        ],
                        "confidence": min(len(mems) / 10, 1.0) * (0.5 + 0.5 * mean_certainty),
                    }
                )

        logger.info(
            "Mined %d patterns from %d time buckets", len(patterns), len(time_buckets)
        )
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
            content = llm_complete(prompt, max_tokens=1000, timeout=60, model=self.llm_model)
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
        """Retrieve precognitions most relevant to the given task string.

        Uses cosine similarity against stored embeddings when available (AC-13),
        falling back to bag-of-words overlap for precognitions without embeddings.
        """
        conn = self._get_conn()
        now = datetime.now().isoformat()
        rows = conn.execute(
            """SELECT id, what, who, confidence, predicted_affect, source_pattern, embedding
               FROM precognitions
               WHERE status = 'pending' AND (expires_at IS NULL OR expires_at > ?)
               ORDER BY confidence DESC LIMIT 20""",
            (now,),
        ).fetchall()

        if not rows:
            return []

        # Try to embed the task for cosine similarity (AC-13)
        task_embedding = None
        try:
            from nima_core.embeddings import embed, cosine_similarity, bytes_to_embedding

            task_embedding = embed(task)
        except Exception:
            pass

        task_words = set(task.lower().split())
        scored = []
        for row in rows:
            rid, what, who, conf, affect, pattern, emb_blob = row

            # Cosine similarity when both embeddings are available
            if task_embedding is not None and emb_blob:
                try:
                    precog_emb = bytes_to_embedding(emb_blob)
                    relevance = cosine_similarity(task_embedding, precog_emb)
                except Exception:
                    # Fallback to bag-of-words
                    what_words = set(what.lower().split())
                    relevance = len(task_words & what_words) / max(len(task_words), 1)
            else:
                # Fallback to bag-of-words for precogs without embeddings
                what_words = set(what.lower().split())
                relevance = len(task_words & what_words) / max(len(task_words), 1)

            score = 0.5 * conf + 0.5 * relevance
            scored.append(
                (score, {"id": rid, "what": what, "who": who, "confidence": conf})
            )

        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:top_k]]

    def inject(self, task: str, top_k: int = 3) -> str:
        """Inject relevant precognitions into a task prompt."""
        relevant = self.get_relevant(task, top_k=top_k)
        if not relevant:
            return task

        lines = ["## PRECOGNITIVE CONTEXT", "Patterns suggest these may be relevant:"]
        for p in relevant:
            conf_pct = int(p["confidence"] * 100)
            line = f"• {p['what']} (confidence: {conf_pct}%)"
            if p.get("who"):
                line += f" — likely involves {p['who']}"
            lines.append(line)
        lines.append("")

        return "\n".join(lines) + task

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


__all__ = ["NimaPrecognition"]


# ── CLI ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.WARNING)
    cmd = sys.argv[1] if len(sys.argv) > 1 else "mine"
    pc = NimaPrecognition()

    if cmd == "mine":
        result = pc.run_mining_cycle()
        print(json.dumps(result, indent=2))
    elif cmd == "status":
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
        n = pc.cleanup_expired()
        print(f"Expired {n} precognitions.")
    else:
        print("Usage: python3 -m nima_core.precognition [mine|status|cleanup]")
        sys.exit(1)
