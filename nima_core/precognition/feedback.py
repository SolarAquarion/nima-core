"""Feedback - Records prediction hits/misses and updates EMA predictor weights.

Compares pending predictions against recent memory nodes using cosine similarity,
records accuracy outcomes, and drives EMA weight updates for source predictors.
"""

from __future__ import annotations

import json
import logging
import time
import sqlite3
from typing import Any, Dict, List, Optional

from nima_core.precognition.storage import PrecognitionStorage
from nima_core.precognition.scoring import EMAWeightTracker

logger = logging.getLogger(__name__)

HIT_THRESHOLD = 0.7


class FeedbackRecorder:
    """Records prediction hits/misses and updates EMA predictor weights."""

    def __init__(self, storage: PrecognitionStorage, ema_tracker: EMAWeightTracker):
        self.storage = storage
        self.ema_tracker = ema_tracker

    def record_matches(self, conn: sqlite3.Connection) -> Dict[str, int]:
        """Match pending predictions against recent memories (last 24 hours).

        For each pending prediction:
        1. Get its embedding from the precognitions table
        2. Compare against recent memory summaries via cosine similarity
        3. If cosine sim > 0.7: record as 'hit'
        4. Log the similarity score as 'evaluated' for sub-threshold matches
        5. Update EMA weights per source predictor

        Also generates a null-model comparison using top-5 entities by frequency
        from the last 7 days, scored against the same memories.

        Returns:
            {"hits": N, "misses": M, "pending": P, "evaluated": E}
        """
        pending = self.storage.get_pending_predictions(limit=200)
        recent_memories = self._get_recent_memories(conn)

        # Pre-compute memory embeddings once (O(M)) instead of per-prediction (O(N*M))
        memory_embeddings: List[tuple] = []
        for memory in recent_memories:
            mem_text = memory.get("summary") or memory.get("text") or ""
            if not mem_text:
                continue
            mem_embedding = self._embed_text(mem_text)
            if mem_embedding is not None:
                memory_embeddings.append((mem_text, mem_embedding))

        # Skip feedback scoring if no memory embeddings are available —
        # recording all as terminal misses would corrupt accuracy stats
        if not memory_embeddings:
            logger.debug("FeedbackRecorder: no valid embeddings, skipping scoring pass")
            return {"hits": 0, "misses": 0, "pending": len(pending), "evaluated": 0}

        hits = 0
        misses = 0
        evaluated = 0

        for pred in pending:
            pred_id: int = pred["id"]
            confidence: float = float(pred.get("confidence") or 0.5)
            emb_blob: Optional[bytes] = pred.get("embedding")

            if emb_blob is None:
                # No embedding available — skip this prediction
                continue

            pred_embedding = self._decode_embedding(emb_blob)
            if pred_embedding is None:
                continue

            best_sim = 0.0
            best_memory_text: Optional[str] = None

            for mem_text, mem_embedding in memory_embeddings:
                sim = self._cosine(pred_embedding, mem_embedding)
                if sim > best_sim:
                    best_sim = sim
                    best_memory_text = mem_text

            if best_sim > HIT_THRESHOLD:
                self.storage.record_accuracy(
                    prediction_id=pred_id,
                    outcome="hit",
                    confidence_at_time=confidence,
                    actual_task=best_memory_text,
                )
                self._update_ema(pred, outcome=1.0)
                hits += 1
            elif best_sim > 0.0:
                # Sub-threshold: log as evaluated for instrumentation; does NOT count as miss
                self.storage.record_accuracy(
                    prediction_id=pred_id,
                    outcome="evaluated",
                    confidence_at_time=confidence,
                    actual_task=best_memory_text,
                )
                self._update_ema(pred, outcome=0.0)
                evaluated += 1  # no: misses — "evaluated" is a distinct category
            else:
                self.storage.record_accuracy(
                    prediction_id=pred_id,
                    outcome="miss",
                    confidence_at_time=confidence,
                    actual_task=None,
                )
                self._update_ema(pred, outcome=0.0)
                misses += 1

        self._run_null_model(conn, recent_memories, memory_embeddings)

        return {
            "hits": hits,
            "misses": misses,
            "pending": len(pending),
            "evaluated": evaluated,
        }

    def _get_recent_memories(self, conn: sqlite3.Connection) -> List[Dict[str, Any]]:
        """Fetch memory nodes from the last 24 hours."""
        cutoff_ms = int(time.time() * 1000) - 86400000
        try:
            rows = conn.execute(
                """SELECT id, text, summary FROM memory_nodes
                   WHERE timestamp > ? AND is_ghost = 0
                   ORDER BY timestamp DESC LIMIT 100""",
                (cutoff_ms,),
            ).fetchall()
        except Exception as exc:
            logger.warning("Failed to fetch recent memories: %s", exc)
            return []
        return [{"id": r[0], "text": r[1], "summary": r[2]} for r in rows]

    def _decode_embedding(self, emb_blob: bytes) -> Optional[List[float]]:
        """Decode a stored BLOB embedding to a float list."""
        try:
            from nima_core.embeddings import bytes_to_embedding
            return bytes_to_embedding(emb_blob)
        except Exception as exc:
            logger.debug("Failed to decode embedding blob: %s", exc)
            return None

    def _embed_text(self, text: str) -> Optional[List[float]]:
        """Embed a text string on the fly."""
        try:
            from nima_core.embeddings import embed
            return embed(text)
        except Exception as exc:
            logger.debug("Failed to embed text: %s", exc)
            return None

    def _cosine(self, vec_a: List[float], vec_b: List[float]) -> float:
        """Compute cosine similarity between two float vectors."""
        try:
            from nima_core.embeddings import cosine_similarity
            return cosine_similarity(vec_a, vec_b)
        except Exception:
            return 0.0

    def _update_ema(self, pred: Dict[str, Any], outcome: float) -> None:
        """Update EMA weights for all source predictors of a prediction."""
        raw = pred.get("source_predictors")
        if not raw:
            return
        try:
            sources: List[str] = json.loads(raw) if isinstance(raw, str) else list(raw)
        except (json.JSONDecodeError, TypeError):
            return
        for name in sources:
            if name:
                self.ema_tracker.update(name, outcome)

    def _run_null_model(
        self,
        conn: sqlite3.Connection,
        recent_memories: List[Dict[str, Any]],
        memory_embeddings: Optional[List[tuple]] = None,
    ) -> None:
        """Generate null predictions from top-5 entities by frequency.

        Scores each entity name against recent memory summaries and logs
        the result as a prediction_accuracy row with actual_task='null_model'.
        """
        cutoff_ms = int(time.time() * 1000) - 7 * 86400000
        try:
            top_entities = conn.execute(
                """SELECT e.name, COUNT(*) as cnt FROM entities e
                   JOIN memory_entities me ON e.id = me.entity_id
                   JOIN memory_nodes mn ON me.memory_id = mn.id
                   WHERE mn.timestamp > ? AND mn.is_ghost = 0
                   GROUP BY e.name ORDER BY cnt DESC LIMIT 5""",
                (cutoff_ms,),
            ).fetchall()
        except Exception as exc:
            logger.debug("Null model entity query failed: %s", exc)
            return

        for name, _cnt in top_entities:
            if not name:
                continue
            entity_embedding = self._embed_text(name)
            best_sim = 0.0
            if memory_embeddings is not None:
                for mem_text, mem_emb in memory_embeddings:
                    if entity_embedding is None:
                        if name.lower() in mem_text.lower():
                            best_sim = max(best_sim, 0.75)
                        continue
                    sim = self._cosine(entity_embedding, mem_emb)
                    best_sim = max(best_sim, sim)
            else:
                for memory in recent_memories:
                    mem_text = memory.get("summary") or memory.get("text") or ""
                    if not mem_text:
                        continue
                    mem_embedding = self._embed_text(mem_text)
                    if mem_embedding is None or entity_embedding is None:
                        if name.lower() in mem_text.lower():
                            best_sim = max(best_sim, 0.75)
                        continue
                    sim = self._cosine(entity_embedding, mem_embedding)
                    best_sim = max(best_sim, sim)

            outcome = "hit" if best_sim > HIT_THRESHOLD else "miss"
            try:
                self.storage.record_accuracy(
                    prediction_id=None,
                    outcome=outcome,
                    confidence_at_time=None,
                    actual_task="null_model",
                )
            except Exception as exc:
                logger.debug("Failed to record null model accuracy: %s", exc)


__all__ = ["FeedbackRecorder"]
