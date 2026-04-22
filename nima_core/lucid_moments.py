"""
NIMA Lucid Memory Moments — Proposal #8
========================================
Surface memories unbidden — like consciousness does.

v2.0: Rewritten to use unified SQLite (nima.db / graph.sqlite) instead of
LadybugDB Cypher. Compatible with both pre- and post-migration deployments.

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

from nima_core.config import NIMA_BOT_NAME, NIMA_DB_PATH, NIMA_HOME, OPENCLAW_SESSION_KEY
from nima_core.llm_config import resolve_llm_config

logger = logging.getLogger(__name__)

# Keywords that indicate a memory should never be surfaced
_TRAUMA_KEYWORDS = [
    "died", "death", "dead", "dying", "killed", "murdered", "suicide",
    "abuse", "abused", "trauma", "traumatic", "ptsd", "rape", "assault",
    "depressed", "depression", "hopeless", "worthless", "hate myself",
    "self-harm", "cutting", "overdose", "hospitalized", "crisis",
    "fired", "bankrupt", "catastrophic", "destroyed", "ruined",
]


def _strip_thinking_tags(text: str) -> str:
    """Strip <think>…</think> and similar reasoning blocks from LLM output."""
    import re
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<reasoning>.*?</reasoning>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"\[thinking\].*?\[/thinking\]", "", text, flags=re.DOTALL | re.IGNORECASE)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines).strip()


def _default_nima_db() -> Path:
    """Resolve the active SQLite DB path from config."""
    return NIMA_DB_PATH


class LucidMoments:
    """
    Selects and surfaces emotionally resonant memories as spontaneous flashbacks.

    Reads from unified SQLite (nima.db or graph.sqlite) — no LadybugDB dependency.

    Memory selection:
    - Age: 3–60 days old (configurable)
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
        ideal_age_range: Tuple[float, float] = (3.0, 60.0),
        warm_keywords: Optional[List[str]] = None,
        persona_prompt: Optional[str] = None,
        trauma_keywords: Optional[List[str]] = None,
        min_total_memories: int = 25,
        min_candidate_count: int = 3,
        session_key: Optional[str] = None,
        include_raw_layers: bool = False,
    ):
        # Resolve SQLite DB path
        if db_path is not None:
            self.db_path: Optional[Path] = Path(db_path).expanduser()
        else:
            candidate = _default_nima_db()
            self.db_path = candidate if candidate.exists() else None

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
            "built", "created", "realized", "understood", "love", "thank",
            "excited", "beautiful", "proud", "together", "feel", "moment",
            "discovered", "insight", "connection", "memory",
        ]
        self.persona_prompt = persona_prompt or (
            "You are an AI assistant with deep memory. A memory just surfaced spontaneously."
        )
        self.trauma_keywords = trauma_keywords or _TRAUMA_KEYWORDS
        self.min_total_memories = max(1, int(min_total_memories))
        self.min_candidate_count = max(1, int(min_candidate_count))
        self.session_key = session_key
        self.include_raw_layers = include_raw_layers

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
                    str(k)
                    for k in json.loads(self.suppression_path.read_text()).keys()
                )
            except Exception:
                pass
        return set()

    # ── Timing gate ───────────────────────────────────────────────────────────

    def _is_good_timing(self) -> Tuple[bool, str]:
        """Return (ok, reason) for whether now is a good time to surface."""
        now = datetime.now()
        hour = now.hour
        qs, qe = self.quiet_hours
        if qs > qe:  # wraps midnight
            in_quiet = hour >= qs or hour < qe
        else:
            in_quiet = qs <= hour < qe

        if in_quiet:
            return False, "quiet hours"

        state = self._load_state()
        today = now.strftime("%Y-%m-%d")
        if state.get("last_day") != today:
            state["count_today"] = 0
            state["last_day"] = today
            self._save_state(state)

        if state.get("count_today", 0) >= self.max_per_day:
            return False, "daily limit reached"

        last = state.get("last_surfaced_at")
        if last:
            try:
                hours_since = (
                    now - datetime.fromisoformat(last)
                ).total_seconds() / 3600
                if hours_since < self.min_gap_hours:
                    return False, f"only {hours_since:.1f}h since last"
            except Exception:
                pass

        return True, "ok"

    # ── Candidate scoring ─────────────────────────────────────────────────────

    def _score_memory(
        self, text: str, timestamp_ms: float, layer: str,
        uncertainty: float = 0.5, last_consolidated: float = 0.0,
    ) -> float:
        """Score a memory for flashback candidacy (0 = skip, >0 = candidate)."""
        now_ms = datetime.now().timestamp() * 1000
        age_days = (now_ms - float(timestamp_ms or now_ms)) / 86_400_000

        if age_days < self.ideal_age_min or age_days > self.ideal_age_max:
            return 0.0

        ideal_peak = (self.ideal_age_min + self.ideal_age_max) / 2
        spread = (self.ideal_age_max - self.ideal_age_min) / 4
        age_score = math.exp(-0.5 * ((age_days - ideal_peak) / spread) ** 2)

        layer_bonus = {
            "contemplation": 1.0,
            "episodic": 0.8,
            "semantic": 0.7,
            "legacy_vsa": 0.6,
            "input": 0.1,
            "output": 0.1,
        }.get(str(layer), 0.4)

        richness = min(1.0, len(str(text or "")) / 300)
        text_lower = str(text or "").lower()
        warm_score = min(
            1.0,
            sum(1 for w in self.warm_keywords if w in text_lower) / 3,
        )

        certainty = 1.0 - uncertainty
        # consolidation_recency: Gaussian peak at 7 days post-consolidation, spread 5
        if last_consolidated:
            days_since = (now_ms - last_consolidated) / 86_400_000
            consol_recency = math.exp(-0.5 * ((days_since - 7.0) / 5.0) ** 2)
        else:
            consol_recency = 0.0  # never consolidated

        return round(
            0.25 * age_score +
            0.20 * layer_bonus +
            0.15 * richness +
            0.15 * warm_score +
            0.15 * certainty +
            0.10 * consol_recency,
            3,
        )

    def _passes_safety(self, text: str) -> bool:
        text_lower = str(text or "").lower()
        return not any(kw in text_lower for kw in self.trauma_keywords)

    # ── Candidate pool (SQLite) ───────────────────────────────────────────────

    def _open_source(self) -> Optional[sqlite3.Connection]:
        if self.db_path is None or not self.db_path.exists():
            return None
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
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
            # Filter out dream distillation summaries - they have timestamps from
            # when consolidation ran but contain old content. Use text content to
            # exclude them and get genuine recent memories.
            #
            # NOTE: Distillation memories should now use the original session timestamp
            # (via --timestamp flag added to capture_distillate), so they will have
            # correct timestamps and pass the age filter. This filter removes old
            # distillation content that predates the fix.


            # Base layers — contemplative memories first
            layers = ['contemplation', 'episodic', 'semantic', 'legacy_vsa']
            if self.include_raw_layers:
                layers.extend(['input', 'output'])

            placeholders = ','.join(f"'{l}'" for l in layers)
            rows = src.execute(
                f"""
                SELECT id, text, timestamp, layer, COALESCE(uncertainty, 0.5) as uncertainty, last_consolidated
                FROM memory_nodes
                WHERE is_ghost = 0
                  AND layer IN ({placeholders})
                  AND text NOT LIKE '%[Episodic distillation%'
                  AND text NOT LIKE '%Session February%'
                  AND text NOT LIKE '%Session January%'
                  AND text NOT LIKE '%Session March%'
                  AND text NOT LIKE '%Session April%'
                ORDER BY
                  CASE layer
                    WHEN 'contemplation' THEN 0
                    WHEN 'episodic' THEN 1
                    WHEN 'semantic' THEN 2
                    WHEN 'legacy_vsa' THEN 3
                    WHEN 'input' THEN 4
                    WHEN 'output' THEN 5
                    ELSE 6
                  END,
                  timestamp DESC
                LIMIT 3000
                """
            ).fetchall()
        except Exception as e:
            logger.error("Candidate query failed: %s", e)
            report["reason"] = "candidate query failed"
            src.close()
            return report
        finally:
            src.close()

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
            unc = float(row[4]) if row[4] is not None else 0.5
            last_consol = float(row[5]) if row[5] is not None else 0.0
            mid_str = str(mid) if mid is not None else ""
            if mid_str in suppressed or mid_str in recently_surfaced:
                continue
            ts = float(ts_ms or 0)
            if ts == 0:
                continue
            if not self._passes_safety(text):
                continue
            score = self._score_memory(
                str(text or ""), ts, str(layer or ""),
                uncertainty=unc, last_consolidated=last_consol,
            )
            if score > 0.1:
                candidates.append(
                    {
                        "id": int(mid),
                        "text": str(text or ""),
                        "timestamp": ts,
                        "score": score,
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
            f"{str(memory.get('text', ''))[:600]}\n\n"
            "Transform this into a brief, organic 1–3 sentence message. "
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
        if self.db_path is None or not self.db_path.exists():
            return
        try:
            # Use read-write connection for the write
            conn = sqlite3.connect(str(self.db_path))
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
                        NIMA_BOT_NAME,
                    ),
                )
            conn.commit()
            conn.close()
            logger.debug("Boosted strength for memory %s", memory_id)
        except Exception as e:
            logger.warning("Strength boost failed for memory %s: %s", memory_id, e)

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
                "No lucid moment surfaced: %s", pool.get("reason", "no suitable candidate")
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
    parser.add_argument("--status", action="store_true", help="Show status without surfacing")
    parser.add_argument("--force", action="store_true", help="Skip timing gates, surface immediately")
    parser.add_argument("--dry-run", action="store_true", help="Select + enrich but don't deliver")
    parser.add_argument("--db", default=None, help="Path to SQLite memory DB")
    parser.add_argument("--api-key", default=None, help="LLM API key")
    parser.add_argument("--api-url", default=None, help="LLM base URL override")
    parser.add_argument("--model", default=None, help="LLM model override")
    parser.add_argument("--min-total-memories", type=int, default=25)
    parser.add_argument("--min-candidate-count", type=int, default=3)
    parser.add_argument("--session-key", default=None)
    parser.add_argument("--include-raw-layers", action="store_true", help="Include input/output layers (default: off)")
    args = parser.parse_args()

    nima_home = str(NIMA_HOME)
    session_key = args.session_key or OPENCLAW_SESSION_KEY

    delivered_text: List[str] = []

    def capture_or_print(text: str) -> None:
        delivered_text.append(text)
        if not args.dry_run:
            pending = os.path.join(nima_home, "memory", "pending_lucid_moment.txt")
            os.makedirs(os.path.dirname(pending), exist_ok=True)
            with open(pending, "w") as f:
                f.write(text)
            print(f"✅ Lucid moment written to: {pending}\n\n{text}")

    lm = LucidMoments(
        db_path=args.db,
        llm_base_url=args.api_url,
        llm_api_key=args.api_key or "",
        llm_model=args.model,
        delivery_callback=capture_or_print,
        min_total_memories=args.min_total_memories,
        min_candidate_count=args.min_candidate_count,
        session_key=session_key,
        include_raw_layers=args.include_raw_layers,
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
