"""
NIMA Lucid Memory Moments — Proposal #8
========================================
Surface memories unbidden — like consciousness does.

v2.0: Uses unified SQLite (nima.db) instead of legacy split stores.

Usage:
    from nima_core.lucid_moments import LucidMoments

    def send_to_user(text: str):
        print(f"💭 {text}")

    lm = LucidMoments(delivery_callback=send_to_user)

    # Run on a heartbeat / periodic cron
    delivered = lm.maybe_surface()
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from nima_core.config import NIMA_DB_PATH
from nima_core.llm_config import resolve_llm_config
from nima_core.storage.unified_db import get_memory_with_entities, get_unified_conn

logger = logging.getLogger(__name__)

# Keywords that indicate a memory should never be surfaced
_TRAUMA_KEYWORDS = [
    "died",
    "death",
    "dead",
    "dying",
    "killed",
    "murdered",
    "suicide",
    "abuse",
    "abused",
    "trauma",
    "traumatic",
    "ptsd",
    "rape",
    "assault",
    "depressed",
    "depression",
    "hopeless",
    "worthless",
    "hate myself",
    "self-harm",
    "cutting",
    "overdose",
    "hospitalized",
    "crisis",
    "fired",
    "bankrupt",
    "catastrophic",
    "destroyed",
    "ruined",
]


def _strip_thinking_tags(text: str) -> str:
    """Strip  <think> … </think>  and similar reasoning blocks from LLM output."""
    import re

    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(
        r"<reasoning>.*?</reasoning>", "", text, flags=re.DOTALL | re.IGNORECASE
    )
    text = re.sub(
        r"\[thinking\].*?\[/thinking\]", "", text, flags=re.DOTALL | re.IGNORECASE
    )
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines).strip()


def _clean_lucid_text(text: str) -> str:
    """Normalize surfaced lucid text before writing/delivery."""
    text = _strip_thinking_tags(text or "")
    text = text.strip()
    return text


def _default_nima_db() -> Path:
    """Return the configured unified NIMA database path."""
    return Path(NIMA_DB_PATH).expanduser()


class LucidMoments:
    """
    Selects and surfaces emotionally resonant memories as spontaneous flashbacks.

    Reads from unified SQLite (nima.db) — no legacy split-DB/LadybugDB dependency.

    Memory selection:
    - Age: 3–30 days old (configurable)
    - Layer: contemplation > episodic > semantic
    - Content: emotional richness, not previously surfaced
    - Safety: no trauma keywords
    """

    DEFAULT_STATE_PATH = "~/.nima/memory/lucid_moments_state.json"

    def __init__(
        self,
        db_path: Optional[str] = None,
        llm_base_url: Optional[str] = None,
        llm_api_key: Optional[str] = None,
        llm_model: Optional[str] = None,
        delivery_callback: Optional[Callable[[str], None]] = None,
        state_path: Optional[str] = None,
        suppression_path: Optional[str] = None,
        quiet_hours: Tuple[int, int] = (23, 9),
        min_gap_hours: float = 4.0,
        max_per_day: int = 3,
        ideal_age_range: Tuple[float, float] = (3.0, 30.0),
        warm_keywords: Optional[List[str]] = None,
        persona_prompt: Optional[str] = None,
        trauma_keywords: Optional[List[str]] = None,
        min_total_memories: int = 25,
        min_candidate_count: int = 3,
        session_key: Optional[str] = None,
    ):
        if db_path is not None:
            self.db_path: Optional[Path] = Path(db_path).expanduser()
        else:
            self.db_path = _default_nima_db()

        llm_config = resolve_llm_config(
            api_key=llm_api_key, model=llm_model, base_url=llm_base_url
        )
        self.llm_base_url = llm_config.base_url
        self.llm_api_key = llm_config.api_key
        self.llm_model = llm_config.model
        self.delivery_callback = delivery_callback
        self.state_path = Path(state_path or self.DEFAULT_STATE_PATH).expanduser()
        self.suppression_path = (
            Path(suppression_path).expanduser() if suppression_path else None
        )
        self.quiet_hours = quiet_hours
        self.min_gap_hours = min_gap_hours
        self.max_per_day = max_per_day
        self.ideal_age_min, self.ideal_age_max = ideal_age_range
        self.warm_keywords = warm_keywords or [
            "built",
            "created",
            "realized",
            "understood",
            "love",
            "thank",
            "excited",
            "beautiful",
            "proud",
            "together",
            "feel",
            "moment",
            "discovered",
            "insight",
            "connection",
            "memory",
        ]
        self.persona_prompt = persona_prompt or (
            "You are an AI assistant with deep memory. A memory just surfaced spontaneously."
        )
        self.trauma_keywords = trauma_keywords or _TRAUMA_KEYWORDS
        self.min_total_memories = max(1, int(min_total_memories))
        self.min_candidate_count = max(1, int(min_candidate_count))
        self.session_key = session_key

    # ── State ─────────────────────────────────────────────────────────────────

    def _load_state(self) -> dict:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text())
            except Exception:
                pass
        return {
            "last_surfaced_at": None,
            "surfaced_ids": [],
            "count_today": 0,
            "last_day": None,
        }

    def _save_state(self, state: dict) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(state, indent=2))

    def _get_suppressed_ids(self) -> set:
        if self.suppression_path and self.suppression_path.exists():
            try:
                return set(
                    str(k) for k in json.loads(self.suppression_path.read_text()).keys()
                )
            except Exception:
                pass
        return set()

    def _is_good_timing(self) -> Tuple[bool, str]:
        """Check if it's an appropriate time to surface a memory."""
        now = datetime.now()
        current_hour = now.hour

        # Quiet hours (default: 23:00 - 09:00)
        quiet_start, quiet_end = self.quiet_hours
        if quiet_start <= current_hour or current_hour < quiet_end:
            return False, f"quiet hours ({quiet_start}:00 - {quiet_end}:00)"

        state = self._load_state()

        # Check daily limit
        today = now.strftime("%Y-%m-%d")
        last_day = state.get("last_day")
        count_today = state.get("count_today", 0) if last_day == today else 0

        if count_today >= self.max_per_day:
            return False, f"daily limit reached ({self.max_per_day})"

        # Check minimum gap since last surfacing
        last_surfaced = state.get("last_surfaced_at")
        if last_surfaced:
            last_time = datetime.fromisoformat(last_surfaced)
            hours_since = (now - last_time).total_seconds() / 3600
            if hours_since < self.min_gap_hours:
                return (
                    False,
                    f"too soon ({hours_since:.1f}h < {self.min_gap_hours}h min gap)",
                )

        return True, "ok"

    def _score_memory(self, text: str, timestamp_ms: float, layer: str) -> float:
        """
        Score a memory's lucid moment potential.

        Factors:
        - Age: ideal 3-30 days old
        - Layer: contemplation > episodic > semantic
        - Emotional warmth: presence of warm keywords
        - Novelty: not recently surfaced
        """
        scores = []

        # Age scoring (optimal: 3-30 days)
        age_days = (datetime.now().timestamp() * 1000 - timestamp_ms) / (1000 * 86400)
        if self.ideal_age_min <= age_days <= self.ideal_age_max:
            age_score = 1.0
        elif age_days < self.ideal_age_min:
            age_score = 0.3 + (age_days / self.ideal_age_min) * 0.7
        else:
            age_score = max(0.0, 1.0 - (age_days - self.ideal_age_max) / 30)
        scores.append(age_score)

        # Layer scoring
        layer_scores = {
            "contemplation": 1.0,
            "episodic": 0.8,
            "semantic": 0.6,
            "legacy_vsa": 0.5,
        }
        scores.append(layer_scores.get(layer, 0.5))

        # Warmth scoring
        text_lower = text.lower()
        warm_hits = sum(1 for w in self.warm_keywords if w in text_lower)
        scores.append(min(1.0, warm_hits / 3))

        # Length factor (not too short, not too long)
        length = len(text)
        if 50 <= length <= 500:
            length_score = 1.0
        elif length < 50:
            length_score = length / 50
        else:
            length_score = max(0.5, 1.0 - (length - 500) / 1000)
        scores.append(length_score)

        # Combine with geometric mean (all factors matter)
        final_score = math.prod(scores) ** (1 / len(scores))
        return round(final_score, 3)

    def _passes_safety(self, text: str) -> bool:
        text_lower = str(text or "").lower()
        return not any(kw in text_lower for kw in self.trauma_keywords)

    # ── Candidate pool (SQLite) ───────────────────────────────────────────────

    def _open_source(self) -> Optional[sqlite3.Connection]:
        if self.db_path is None:
            return None
        # get_unified_conn() may return a sqlean.dbapi2 connection wrapper.
        # Forcing sqlite3.Row as the row_factory is incompatible there and
        # breaks candidate queries with:
        #   Row() argument 1 must be sqlite3.Cursor, not sqlean.dbapi2.Cursor
        # The lucid-moments code only uses positional row indexing, so keep the
        # default row representation from the underlying driver.
        conn = get_unified_conn(self.db_path)
        return conn

    def inspect_candidate_pool(self) -> Dict[str, Any]:
        """Inspect the memory pool and select a candidate if ready."""
        report: Dict[str, Any] = {
            "ready": False,
            "reason": "unknown",
            "total_memories": 0,
            "eligible_candidates": 0,
            "candidate": None,
            "top_candidates": [],
        }

        src = self._open_source()
        if src is None:
            report["reason"] = "memory database unavailable"
            return report

        suppressed = self._get_suppressed_ids()
        state = self._load_state()
        recently_surfaced = set(str(i) for i in state.get("surfaced_ids", [])[-50:])

        try:
            rows = src.execute(
                """
                SELECT
                    mn.id,
                    mn.text,
                    mn.timestamp,
                    mn.layer,
                    COUNT(DISTINCT me.entity_id) AS entity_count,
                    COUNT(DISTINCT kr.id) AS relation_count
                FROM memory_nodes mn
                LEFT JOIN memory_entities me ON me.memory_id = mn.id
                LEFT JOIN knowledge_relations kr ON kr.memory_id = mn.id
                WHERE mn.is_ghost = 0
                  AND mn.layer IN ('contemplation', 'episodic', 'semantic', 'legacy_vsa')
                GROUP BY mn.id, mn.text, mn.timestamp, mn.layer
                LIMIT 3000
                """
            ).fetchall()

            report["total_memories"] = len(rows)
            if len(rows) < self.min_total_memories:
                report["reason"] = (
                    f"insufficient memory history ({len(rows)}/{self.min_total_memories})"
                )
                return report

            candidates = []
            for row in rows:
                mid = row[0]
                text = row[1]
                ts_ms = row[2]
                layer = row[3]
                entity_count = int(row[4] or 0)
                relation_count = int(row[5] or 0)
                mid_str = str(mid) if mid is not None else ""
                if mid_str in suppressed or mid_str in recently_surfaced:
                    continue
                ts = float(ts_ms or 0)
                if ts == 0:
                    continue
                if not self._passes_safety(text):
                    continue

                score = self._score_memory(str(text or ""), ts, str(layer or ""))
                score += min(0.2, (entity_count * 0.02) + (relation_count * 0.03))
                score = round(min(score, 1.0), 3)
                if score > 0.1:
                    candidates.append(
                        {
                            "id": int(mid),
                            "text": str(text or ""),
                            "timestamp": ts,
                            "score": score,
                            "core_fact": "",
                            "memory_type": "",
                            "entity_context": [],
                            "relationship_context": [],
                        }
                    )

            report["eligible_candidates"] = len(candidates)
            if len(candidates) < self.min_candidate_count:
                report["reason"] = (
                    f"not enough eligible memories after filtering "
                    f"({len(candidates)}/{self.min_candidate_count})"
                )
                report["top_candidates"] = sorted(
                    candidates, key=lambda x: x["score"], reverse=True
                )[:3]
                return report

            top = sorted(candidates, key=lambda x: x["score"], reverse=True)[:10]

            for candidate in top:
                rich_memory = get_memory_with_entities(src, int(candidate["id"]))
                entities = rich_memory.get("entities", []) if rich_memory else []
                relations = rich_memory.get("relations", []) if rich_memory else []
                kernel = (rich_memory.get("kernel") or {}) if rich_memory else {}
                candidate["core_fact"] = str(kernel.get("core_fact") or "")
                candidate["memory_type"] = str(kernel.get("memory_type") or "")
                candidate["entity_context"] = [
                    f"{ent.get('name')} ({ent.get('type')})"
                    for ent in entities[:6]
                    if ent.get("name")
                ]
                candidate["relationship_context"] = [
                    (
                        f"{rel.get('source', {}).get('name')} "
                        f"{rel.get('relation')} "
                        f"{rel.get('target', {}).get('name')}"
                    )
                    for rel in relations[:5]
                    if rel.get("relation")
                ]

            weights = [c["score"] for c in top]
            total = sum(weights)
            if total <= 0:
                report["reason"] = "candidate scores too weak"
                report["top_candidates"] = top[:3]
                return report

            chosen = random.choices(top, weights=[w / total for w in weights], k=1)[0]
            report["ready"] = True
            report["reason"] = "ok"
            report["candidate"] = chosen
            report["top_candidates"] = top[:3]
            return report
        except Exception as e:
            logger.error("Candidate query failed: %s", e)
            report["reason"] = "candidate query failed"
            return report
        finally:
            src.close()

    def select_candidate(self) -> Optional[dict]:
        report = self.inspect_candidate_pool()
        return report.get("candidate") if report.get("ready") else None

    # ── Enrichment ────────────────────────────────────────────────────────────

    def enrich(self, memory: dict) -> Optional[str]:
        """Transform a raw memory into a natural flashback message via LLM."""
        memory_date = datetime.fromtimestamp(
            float(memory.get("timestamp", 0)) / 1000
        ).strftime("%B %d, %Y")

        user_prompt = (
            f"A memory from {memory_date} just surfaced spontaneously:\n\n"
            f"{str(memory.get('text', ''))[:600]}\n"
            + (
                f"Core fact: {str(memory.get('core_fact', ''))[:180]}\n"
                if memory.get("core_fact")
                else ""
            )
            + (
                "Entities involved: "
                + ", ".join(memory.get("entity_context", [])[:6])
                + "\n"
                if memory.get("entity_context")
                else ""
            )
            + (
                "Known relationships: "
                + "; ".join(memory.get("relationship_context", [])[:4])
                + "\n\n"
                if memory.get("relationship_context")
                else ""
            )
            + "Transform this into a brief, organic 1–3 sentence message. "
            "Start naturally — 'hey, this just came to me...' or similar. "
            "Be specific, warm, and genuine. No formal framing. Just the moment."
        )

        try:
            from nima_core.llm_client import llm_complete

            result = llm_complete(
                user_prompt, max_tokens=250, system=self.persona_prompt
            )
            if result:
                result = _strip_thinking_tags(result)
            return result or memory.get("text", "")[:300]
        except ImportError:
            logger.info("LLM enrichment disabled: llm_client not importable")
            return memory.get("text", "")[:300]
        except Exception as e:
            logger.error("Enrichment failed: %s", e)
        return memory.get("text", "")[:300]

    # ── Strength boost (SQLite) ───────────────────────────────────────────────

    def _strengthen_memory(self, memory_id: int, session_key: str) -> None:
        """Boost the memory's strength in SQLite (no LadybugDB required)."""
        if self.db_path is None:
            return

        conn = None
        try:
            conn = get_unified_conn(self.db_path)
            now_ts = int(datetime.now().timestamp() * 1000)
            conn.execute(
                """
                UPDATE memory_nodes
                SET strength = MIN(1.0, strength * 1.5),
                    last_accessed = ?
                WHERE id = ?
                """,
                (now_ts, memory_id),
            )
            # Record in lucid moments table if it exists — deduplicate by memory_id
            existing = conn.execute(
                "SELECT id FROM nima_lucid_moments WHERE memory_id = ?",
                (memory_id,),
            ).fetchone()
            if not existing:
                conn.execute(
                    """
                    INSERT INTO nima_lucid_moments (memory_id, surfaced_at, bot_name)
                    VALUES (?, ?, ?)
                    """,
                    (
                        memory_id,
                        now_ts,
                        os.environ.get("NIMA_BOT_NAME", "nova"),
                    ),
                )
            conn.commit()
            logger.debug("Boosted strength for memory %s", memory_id)
        except Exception as e:
            logger.warning("Strength boost failed for memory %s: %s", memory_id, e)
        finally:
            if conn is not None:
                conn.close()

    # ── Main entry point ──────────────────────────────────────────────────────

    def maybe_surface(self) -> Optional[str]:
        """Check timing, select a candidate, enrich it, deliver it."""
        ok, reason = self._is_good_timing()
        if not ok:
            logger.debug("Lucid moment skipped: %s", reason)
            return None

        pool = self.inspect_candidate_pool()
        candidate = pool.get("candidate") if pool.get("ready") else None
        if not candidate:
            logger.debug(
                "No lucid moment surfaced: %s",
                pool.get("reason", "no suitable candidate"),
            )
            return None

        enriched = self.enrich(candidate)
        if not enriched:
            return None

        self._strengthen_memory(candidate["id"], self.session_key or "cron")

        state = self._load_state()
        state["last_surfaced_at"] = datetime.now().isoformat()
        state["count_today"] = state.get("count_today", 0) + 1
        surfaced = state.get("surfaced_ids", [])
        surfaced.append(candidate["id"])
        state["surfaced_ids"] = surfaced[-200:]
        self._save_state(state)

        if self.delivery_callback:
            try:
                self.delivery_callback(enriched)
            except Exception as e:
                logger.error("Delivery callback failed: %s", e)

        return enriched

    def force_surface(self) -> Optional[str]:
        """Surface a memory immediately, ignoring timing gates."""
        pool = self.inspect_candidate_pool()
        candidate = pool.get("candidate") if pool.get("ready") else None
        if not candidate:
            return None
        enriched = self.enrich(candidate)
        if enriched:
            self._strengthen_memory(candidate["id"], self.session_key or "cron")
            if self.delivery_callback:
                self.delivery_callback(enriched)
        return enriched


__all__ = ["LucidMoments"]


def main() -> None:
    """CLI entry point: nima-lucid-moments"""
    import argparse

    logging.basicConfig(level=logging.WARNING)

    parser = argparse.ArgumentParser(
        description="NIMA Lucid Memory Moments — surface memories spontaneously"
    )
    parser.add_argument(
        "--status", action="store_true", help="Show status without surfacing"
    )
    parser.add_argument(
        "--force", action="store_true", help="Skip timing gates, surface immediately"
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Select + enrich but don't deliver"
    )
    parser.add_argument("--db", default=None, help="Path to SQLite memory DB")
    parser.add_argument("--api-key", default=None, help="LLM API key")
    parser.add_argument("--api-url", default=None, help="LLM base URL override")
    parser.add_argument("--model", default=None, help="LLM model override")
    parser.add_argument("--min-total-memories", type=int, default=25)
    parser.add_argument("--min-candidate-count", type=int, default=3)
    parser.add_argument("--session-key", default=None)
    args = parser.parse_args()

    nima_home = os.environ.get("NIMA_HOME", os.path.expanduser("~/.nima"))
    session_key = args.session_key or os.environ.get("OPENCLAW_SESSION_KEY", "cron")

    delivered_text: List[str] = []

    def capture_or_print(text: str) -> None:
        cleaned_text = _clean_lucid_text(text)
        delivered_text.append(cleaned_text)
        if not args.dry_run:
            pending = os.path.join(nima_home, "memory", "pending_lucid_moment.txt")
            os.makedirs(os.path.dirname(pending), exist_ok=True)
            with open(pending, "w") as f:
                f.write(cleaned_text)
            print(f"✅ Lucid moment written to: {pending}\n\n{cleaned_text}")

    lm = LucidMoments(
        db_path=args.db,
        llm_base_url=args.api_url,
        llm_api_key=args.api_key or "",
        llm_model=args.model,
        delivery_callback=capture_or_print,
        min_total_memories=args.min_total_memories,
        min_candidate_count=args.min_candidate_count,
        session_key=session_key,
    )

    if args.status:
        ok, reason = lm._is_good_timing()
        pool = lm.inspect_candidate_pool()
        ready = ok and bool(pool.get("ready"))
        print(
            f"{'Ready ✅' if ready else '⏸ Not ready'}: "
            f"{reason if not ok else pool.get('reason', 'ok')}"
        )
        print(
            f"Memory pool: {pool.get('total_memories', 0)} total | "
            f"{pool.get('eligible_candidates', 0)} eligible"
        )
        candidate = pool.get("candidate")
        if candidate:
            preview = (candidate.get("text") or "")[:80].replace("\n", " ")
            print(f"Candidate: [{candidate.get('id')}] {preview}...")
        else:
            print("No useful lucid signal yet.")
        return

    result = lm.force_surface() if args.force else lm.maybe_surface()

    if not result:
        if args.dry_run:
            pool = lm.inspect_candidate_pool()
            candidate = pool.get("candidate")
            if candidate:
                print(f"[DRY RUN] Candidate: {candidate.get('text', '')[:120]}")
            else:
                print("⏸ No lucid signal yet.")
        else:
            print("no_signal")
    elif args.dry_run:
        preview = delivered_text[-1] if delivered_text else result
        print(f"[DRY RUN] Would deliver:\n{preview}")


if __name__ == "__main__":
    main()
