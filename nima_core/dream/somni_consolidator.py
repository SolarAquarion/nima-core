"""
SOMNI-NIMA Three-Phase Dream Consolidator
==========================================
Uncertainty-gated consolidation inspired by SOMNI paper.
Wraps existing DreamConsolidator with three biological phases:

Phase 1 - REACTIVATION: Re-embed stale memories, build activation
          cohorts via Hebbian neighbor traversal, noisy VSA blend.

Phase 2 - INTEGRATION: Pattern detection + insight generation on
          gated subset only. Hebbian cohort strengthening at sleep
          learning rate. Dream memory generation from cluster Gaussians.

Phase 3 - STABILIZATION: Re-score uncertainty post-consolidation,
          update consolidation_epoch, enhanced Darwinism.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import struct
import time
from typing import Any, Dict, List, Optional

from nima_core.config import (
    SOMNI_CONSOLIDATION_PERCENTILE,
    SOMNI_DREAM_RATIO,
    SOMNI_MAX_DREAM_MEMORIES,
    SOMNI_MIN_CLUSTER_SIZE,
    SOMNI_NOISE_STD,
    SOMNI_SLEEP_EPOCHS,
    SOMNI_SLEEP_LEARNING_RATE,
)
from nima_core.logging_config import get_logger

logger = get_logger(__name__)


class SOMNIConsolidator:
    """Uncertainty-gated three-phase dream consolidator.

    Wraps the existing :class:`DreamConsolidator` and delegates to it
    when SOMNI processing is not applicable (e.g. no memories, errors).
    """

    def __init__(
        self,
        base_consolidator: Any,
        uncertainty_scorer: Optional[Any] = None,
    ) -> None:
        self.base = base_consolidator
        self.db_path = str(self.base.db_path)
        self.bot_name = self.base.bot_name

        # Config
        self.sleep_learning_rate = SOMNI_SLEEP_LEARNING_RATE
        self.dream_ratio = SOMNI_DREAM_RATIO
        self.noise_std = SOMNI_NOISE_STD
        self.sleep_epochs = SOMNI_SLEEP_EPOCHS
        self.consolidation_percentile = SOMNI_CONSOLIDATION_PERCENTILE
        self.max_dream_memories = SOMNI_MAX_DREAM_MEMORIES
        self.min_cluster_size = SOMNI_MIN_CLUSTER_SIZE

        if uncertainty_scorer is not None:
            self.scorer = uncertainty_scorer
        else:
            from nima_core.dream.uncertainty_scorer import UncertaintyScorer

            self.scorer = UncertaintyScorer(db_path=self.db_path)

    # ── Main orchestrator ─────────────────────────────────────────────────

    def run(self, hours: int = 24, verbose: bool = False) -> Dict:
        """Run three-phase SOMNI consolidation cycle."""
        session_id = hashlib.sha256(
            f"somni_{self.bot_name}_{time.time()}".encode()
        ).hexdigest()[:12]
        started_at = int(time.time())

        # Phase 0: Score all memories
        if verbose:
            logger.info("SOMNI Phase 0: Scoring uncertainty...")

        scores = self.scorer.score_all()
        if not scores:
            logger.info("SOMNI: No memories to score, falling back to base.")
            # Signal DreamConsolidator.run() to skip SOMNI re-entry for this call.
            # Reset happens in consolidator.py's finally clause after run() returns.
            self.base._somni_fallback = True
            return self.base.run(hours=hours, verbose=verbose)

        # Select top percentile by uncertainty
        selected_ids = self.scorer.select_for_consolidation(scores)
        if not selected_ids:
            logger.info("SOMNI: No memories selected for consolidation.")
            self.base._somni_fallback = True
            return self.base.run(hours=hours, verbose=verbose)

        # Persist scores
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        try:
            self.scorer.persist_scores(scores, conn=conn)

            # Load full memory data for selected IDs
            uncertain_memories = self._load_memories_by_ids(conn, selected_ids)
            if not uncertain_memories:
                logger.info("SOMNI: Could not load selected memories.")
                self.base._somni_fallback = True
                return self.base.run(hours=hours, verbose=verbose)

            if verbose:
                logger.info(
                    "SOMNI: Scored %d memories, selected %d (top %.0f%%) for consolidation.",
                    len(scores),
                    len(uncertain_memories),
                    self.consolidation_percentile * 100,
                )

            # Phase 1: Reactivation
            if verbose:
                logger.info("SOMNI Phase 1: Reactivation...")
            reactivation_stats = self.phase_reactivation(uncertain_memories, conn)

            # Phase 2: Integration (repeat for sleep epochs)
            integration_stats: Dict[str, int] = {
                "patterns_found": 0,
                "insights_generated": 0,
                "connections_found": 0,
                "edges_strengthened": 0,
                "dreams_generated": 0,
            }
            cohorts = reactivation_stats.get("_cohorts", [])

            for epoch in range(self.sleep_epochs):
                if verbose:
                    logger.info(
                        "SOMNI Phase 2: Integration epoch %d/%d...",
                        epoch + 1,
                        self.sleep_epochs,
                    )
                epoch_stats = self.phase_integration(
                    uncertain_memories, cohorts, conn
                )
                for key in integration_stats:
                    integration_stats[key] += epoch_stats.get(key, 0)

            # Phase 3: Stabilization
            if verbose:
                logger.info("SOMNI Phase 3: Stabilization...")
            consolidated_ids = [m["id"] for m in uncertain_memories]
            stabilization_stats = self.phase_stabilization(consolidated_ids, conn)

            # Log consolidation run
            ended_at = int(time.time())
            try:
                conn.execute(
                    """
                    INSERT INTO somni_consolidation_runs
                    (session_id, phase, started_at, ended_at,
                     memories_scored, memories_selected, memories_reactivated,
                     memories_integrated, memories_stabilized,
                     uncertainty_threshold, dream_memories_generated,
                     hebbian_edges_strengthened, bot_name)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session_id,
                        "full_cycle",
                        started_at,
                        ended_at,
                        len(scores),
                        len(selected_ids),
                        reactivation_stats.get("memories_reactivated", 0),
                        len(uncertain_memories),
                        stabilization_stats.get("memories_stabilized", 0),
                        self.consolidation_percentile,
                        integration_stats.get("dreams_generated", 0),
                        integration_stats.get("edges_strengthened", 0),
                        self.bot_name,
                    ),
                )
                conn.commit()
            except Exception as exc:
                logger.warning("Failed to log SOMNI consolidation run: %s", exc)

            # Build result
            result = {
                "session_id": session_id,
                "somni_enabled": True,
                "memories_scored": len(scores),
                "memories_selected": len(selected_ids),
                "memories_in": len(uncertain_memories),
                "reactivation": reactivation_stats,
                "integration": integration_stats,
                "stabilization": stabilization_stats,
                "sleep_epochs": self.sleep_epochs,
                "summary": (
                    f"SOMNI consolidation: scored {len(scores)} memories, "
                    f"selected {len(selected_ids)} uncertain, "
                    f"{reactivation_stats.get('cohorts_formed', 0)} cohorts formed, "
                    f"{integration_stats.get('patterns_found', 0)} patterns, "
                    f"{integration_stats.get('insights_generated', 0)} insights, "
                    f"{integration_stats.get('dreams_generated', 0)} dream memories, "
                    f"{stabilization_stats.get('memories_stabilized', 0)} stabilized."
                ),
                "dry_run": self.base.dry_run,
            }

            if verbose:
                logger.info(result["summary"])

            return result
        finally:
            conn.close()

    # ── Phase 1: Reactivation ─────────────────────────────────────────────

    def phase_reactivation(
        self, uncertain_memories: List[Dict], conn: sqlite3.Connection
    ) -> Dict:
        """Re-embed stale memories, build activation cohorts, noisy VSA blend."""
        stats: Dict[str, Any] = {
            "memories_reactivated": 0,
            "embeddings_refreshed": 0,
            "cohorts_formed": 0,
            "vectors_blended": 0,
            "_cohorts": [],
        }

        cohorts: List[List[Dict]] = []

        for mem in uncertain_memories:
            stats["memories_reactivated"] += 1

            # Re-embed if stale (no embedding or empty)
            if not mem.get("embedding"):
                try:
                    from nima_core.embeddings import embed, EMBEDDING_MODEL

                    new_emb = embed(mem.get("text", "") or mem.get("summary", "") or "")
                    if new_emb and any(v != 0.0 for v in new_emb):
                        emb_blob = struct.pack(f"{len(new_emb)}f", *new_emb)
                        conn.execute(
                            "UPDATE memory_nodes SET embedding = ? WHERE id = ?",
                            (emb_blob, mem["id"]),
                        )
                        mem["embedding"] = new_emb
                        mem["_embedding_decoded"] = new_emb
                        stats["embeddings_refreshed"] += 1
                except Exception as exc:
                    logger.debug("Re-embedding failed for memory %s: %s", mem["id"], exc)

            # Build activation cohort via Hebbian neighbor traversal (2-hop)
            cohort = [mem]
            neighbor_ids = self._get_hebbian_neighbors(mem["id"], conn, min_weight=0.1)
            # 2nd hop: neighbors of neighbors
            second_hop_ids: set = set()
            for nid in neighbor_ids:
                second_hop_ids.update(
                    self._get_hebbian_neighbors(nid, conn, min_weight=0.1)
                )
            all_neighbor_ids = set(neighbor_ids) | second_hop_ids
            all_neighbor_ids.discard(mem["id"])

            if all_neighbor_ids:
                neighbor_mems = self._load_memories_by_ids(
                    conn, list(all_neighbor_ids)
                )
                cohort.extend(neighbor_mems)

            if len(cohort) > 1:
                cohorts.append(cohort)
                stats["cohorts_formed"] += 1

        # Noisy VSA blend per cohort
        for cohort in cohorts:
            embeddings = []
            for m in cohort:
                emb = m.get("_embedding_decoded") or self._decode_embedding(
                    m.get("embedding")
                )
                if emb:
                    embeddings.append(emb)

            if len(embeddings) >= 2:
                try:
                    from nima_core.dream.vsa_blender import blend_dream_vector_noisy

                    blended = blend_dream_vector_noisy(
                        embeddings, noise_std=self.noise_std
                    )
                    if blended is not None:
                        # Store cohort vector in dream_vectors
                        cohort_id = f"somni_cohort_{cohort[0]['id']}"
                        vector_blob = struct.pack(
                            f"{len(blended)}f", *blended.tolist()
                        )
                        try:
                            conn.execute(
                                "INSERT OR REPLACE INTO dream_vectors "
                                "(session_id, vector, created_at) VALUES (?, ?, ?)",
                                (cohort_id, vector_blob, int(time.time())),
                            )
                        except Exception as exc:
                            logger.debug("Failed to store cohort vector: %s", exc)
                        stats["vectors_blended"] += 1
                except ImportError:
                    pass
                except Exception as exc:
                    logger.debug("VSA blend failed: %s", exc)

        conn.commit()
        stats["_cohorts"] = cohorts
        return stats

    # ── Phase 2: Integration ──────────────────────────────────────────────

    def phase_integration(
        self,
        uncertain_memories: List[Dict],
        cohorts: List[List[Dict]],
        conn: sqlite3.Connection,
    ) -> Dict:
        """Pattern detection, insight generation, Hebbian strengthening, dream gen."""
        stats: Dict[str, int] = {
            "patterns_found": 0,
            "insights_generated": 0,
            "connections_found": 0,
            "edges_strengthened": 0,
            "dreams_generated": 0,
        }

        # Pattern detection on gated subset
        try:
            from nima_core.dream.pattern_detector import PatternDetector

            detector = PatternDetector(list(self.base.patterns))
            new_patterns = detector.detect_patterns(uncertain_memories)
            stats["patterns_found"] = len(new_patterns)
        except Exception as exc:
            logger.warning("SOMNI pattern detection failed: %s", exc)
            new_patterns = []

        # Insight generation
        try:
            from nima_core.dream.insight_generator import InsightGenerator

            generator = InsightGenerator()
            insights = generator.generate_insights(uncertain_memories, new_patterns)
            connections = generator.generate_connections(uncertain_memories)
            stats["insights_generated"] = len(insights)
            stats["connections_found"] = len(connections)
        except Exception as exc:
            logger.warning("SOMNI insight generation failed: %s", exc)

        # Hebbian cohort strengthening at sleep learning rate
        try:
            from nima_core.storage.hebbian_updater import HebbianGraphUpdater

            updater = HebbianGraphUpdater(
                db_path=self.db_path,
                learning_rate=self.sleep_learning_rate,
            )
            for cohort in cohorts:
                node_ids = [m["id"] for m in cohort if isinstance(m.get("id"), int)]
                if len(node_ids) >= 2:
                    edges = updater.update_from_query_result(node_ids)
                    stats["edges_strengthened"] += edges
        except Exception as exc:
            logger.warning("SOMNI Hebbian strengthening failed: %s", exc)

        # Dream memory generation
        if self.max_dream_memories > 0:
            dreams = self._generate_dream_memories(uncertain_memories, conn)
            stats["dreams_generated"] = len(dreams)

        return stats

    # ── Phase 3: Stabilization ────────────────────────────────────────────

    def phase_stabilization(
        self, consolidated_ids: List[int], conn: sqlite3.Connection
    ) -> Dict:
        """Re-score uncertainty, update epoch, run Darwinism."""
        stats: Dict[str, Any] = {
            "memories_stabilized": 0,
            "mean_uncertainty_before": 0.0,
            "mean_uncertainty_after": 0.0,
            "darwinism_stats": {},
        }

        if not consolidated_ids:
            return stats

        # Capture pre-stabilization uncertainty
        try:
            rows = conn.execute(
                "SELECT COALESCE(uncertainty, 0.5) FROM memory_nodes WHERE id IN ({})".format(
                    ",".join("?" * len(consolidated_ids))
                ),
                consolidated_ids,
            ).fetchall()
            if rows:
                stats["mean_uncertainty_before"] = sum(r[0] for r in rows) / len(rows)
        except Exception as e:
            logger.debug("consolidation run logging failed: %s", e)

        # Re-score consolidated memories
        post_scores = self.scorer.score_all(limit=len(consolidated_ids) + 100)
        score_map: Dict[int, float] = {}
        for s in post_scores:
            if s["id"] in consolidated_ids:
                score_map[s["id"]] = s["uncertainty"]

        # Update consolidation_epoch and uncertainty
        now_ms = int(time.time() * 1000)
        updated = 0
        for mid in consolidated_ids:
            new_uncertainty = score_map.get(mid, 0.5)
            try:
                conn.execute(
                    """
                    UPDATE memory_nodes
                    SET consolidation_epoch = COALESCE(consolidation_epoch, 0) + 1,
                        last_consolidated = ?,
                        uncertainty = ?
                    WHERE id = ?
                    """,
                    (now_ms, new_uncertainty, mid),
                )
                updated += 1
            except Exception as exc:
                logger.debug("Failed to update memory %s: %s", mid, exc)

        conn.commit()
        stats["memories_stabilized"] = updated

        # Capture post-stabilization uncertainty
        if score_map:
            stats["mean_uncertainty_after"] = sum(score_map.values()) / len(score_map)

        # Enhanced Darwinism
        try:
            from nima_core.darwinism import DarwinianEngine

            darwin = DarwinianEngine(db_path=self.db_path)
            darwin_stats = darwin.run_cycle(seeds=5)
            stats["darwinism_stats"] = darwin_stats
        except Exception as exc:
            logger.warning("SOMNI Darwinism failed: %s", exc)

        return stats

    # ── Private helpers ───────────────────────────────────────────────────

    def _load_memories_by_ids(
        self, conn: sqlite3.Connection, ids: List[int]
    ) -> List[Dict]:
        """Load memory_nodes rows by ID list."""
        if not ids:
            return []
        placeholders = ",".join("?" * len(ids))
        try:
            rows = conn.execute(
                f"""
                SELECT id, embedding, timestamp, layer, strength, text,
                       COALESCE(uncertainty, 0.5) as uncertainty,
                       affect_json, last_accessed, consolidation_epoch,
                       summary
                FROM memory_nodes
                WHERE id IN ({placeholders})
                """,
                ids,
            ).fetchall()
        except sqlite3.OperationalError as exc:
            # Fallback: some schemas may not have all columns
            logger.debug("Memory load with full schema failed: %s. Trying minimal.", exc)
            try:
                rows = conn.execute(
                    f"""
                    SELECT id, embedding, timestamp, layer, strength, text
                    FROM memory_nodes
                    WHERE id IN ({placeholders})
                    """,
                    ids,
                ).fetchall()
            except Exception:
                return []

        memories = []
        for row in rows:
            mem: Dict[str, Any] = {}
            if hasattr(row, "keys"):
                mem = dict(row)
            else:
                col_names = [
                    "id", "embedding", "timestamp", "layer", "strength", "text",
                    "uncertainty", "affect_json", "last_accessed",
                    "consolidation_epoch", "summary",
                ]
                for i, val in enumerate(row):
                    if i < len(col_names):
                        mem[col_names[i]] = val

            # Pre-decode embedding
            emb_raw = mem.get("embedding")
            if emb_raw and isinstance(emb_raw, bytes):
                try:
                    from nima_core.embeddings import bytes_to_embedding

                    mem["_embedding_decoded"] = bytes_to_embedding(emb_raw)
                except Exception:
                    pass

            memories.append(mem)

        return memories

    def _get_hebbian_neighbors(
        self, node_id: int, conn: sqlite3.Connection, min_weight: float = 0.1
    ) -> List[int]:
        """Query hebbian_edges for strong neighbors of node_id."""
        neighbors: List[int] = []
        try:
            rows = conn.execute(
                "SELECT node_a, node_b FROM hebbian_edges "
                "WHERE (node_a = ? OR node_b = ?) AND weight > ?",
                (node_id, node_id, min_weight),
            ).fetchall()
            for row in rows:
                other = row[1] if row[0] == node_id else row[0]
                neighbors.append(other)
        except sqlite3.OperationalError:
            # hebbian_edges table may not exist
            pass
        return neighbors

    @staticmethod
    def _decode_embedding(emb_raw: Any) -> Optional[List[float]]:
        """Decode embedding from bytes or return as-is if already a list."""
        if emb_raw is None:
            return None
        if isinstance(emb_raw, (list, tuple)):
            return list(emb_raw)
        if isinstance(emb_raw, bytes):
            try:
                from nima_core.embeddings import bytes_to_embedding

                return bytes_to_embedding(emb_raw)
            except Exception:
                return None
        return None

    def _generate_dream_memories(
        self, uncertain_memories: List[Dict], conn: sqlite3.Connection
    ) -> List[Dict]:
        """Cluster uncertain memories and generate synthetic dream memories."""
        dreams: List[Dict] = []

        # Decode all embeddings
        emb_map: Dict[int, List[float]] = {}
        for mem in uncertain_memories:
            emb = mem.get("_embedding_decoded") or self._decode_embedding(
                mem.get("embedding")
            )
            if emb:
                emb_map[mem["id"]] = emb

        if len(emb_map) < self.min_cluster_size:
            return dreams

        # Simple greedy clustering by cosine similarity
        from nima_core.embeddings import cosine_similarity

        remaining = set(emb_map.keys())
        clusters: List[List[int]] = []

        while remaining and len(clusters) < self.max_dream_memories:
            seed = next(iter(remaining))
            remaining.remove(seed)
            cluster = [seed]

            for mid in list(remaining):
                sim = cosine_similarity(emb_map[seed], emb_map[mid])
                if sim > 0.7:
                    cluster.append(mid)
                    remaining.discard(mid)

            if len(cluster) >= self.min_cluster_size:
                clusters.append(cluster)

        if not clusters:
            return dreams

        # Build memory lookup
        mem_lookup: Dict[int, Dict] = {m["id"]: m for m in uncertain_memories}

        for cluster_ids in clusters:
            if len(dreams) >= self.max_dream_memories:
                break

            # Compute centroid
            cluster_embs = [emb_map[mid] for mid in cluster_ids if mid in emb_map]
            if not cluster_embs:
                continue

            dim = len(cluster_embs[0])
            centroid = [
                sum(e[d] for e in cluster_embs) / len(cluster_embs)
                for d in range(dim)
            ]

            # Add Gaussian noise
            try:
                import numpy as np

                noise = np.random.normal(0, self.noise_std, dim)
                dream_emb = [centroid[d] + noise[d] for d in range(dim)]
            except ImportError:
                import random

                dream_emb = [
                    centroid[d] + random.gauss(0, self.noise_std) for d in range(dim)
                ]

            # Normalize
            norm = sum(v * v for v in dream_emb) ** 0.5
            if norm > 0:
                dream_emb = [v / norm for v in dream_emb]

            # Generate dream text via LLM
            cluster_summaries = []
            for mid in cluster_ids[:5]:
                mem = mem_lookup.get(mid, {})
                text = (
                    mem.get("text") or mem.get("summary") or ""
                )[:200].strip()
                if text:
                    cluster_summaries.append(text)

            dream_text = self._generate_dream_text(cluster_summaries)
            if not dream_text:
                continue

            # Store in dream_memories
            emb_blob = struct.pack(f"{len(dream_emb)}f", *dream_emb)
            try:
                conn.execute(
                    """
                    INSERT INTO dream_memories
                    (source_cluster, text, embedding, uncertainty, layer,
                     created_at, consolidation_session, strength)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        json.dumps(cluster_ids),
                        dream_text,
                        emb_blob,
                        0.3,
                        "dream",
                        int(time.time()),
                        f"somni_{self.bot_name}",
                        0.6,
                    ),
                )
                dreams.append(
                    {"cluster_ids": cluster_ids, "text": dream_text}
                )
            except Exception as exc:
                logger.debug("Failed to store dream memory: %s", exc)

        conn.commit()
        return dreams

    @staticmethod
    def _generate_dream_text(cluster_summaries: List[str]) -> Optional[str]:
        """Generate synthetic dream text from cluster summaries via LLM."""
        if not cluster_summaries:
            return None

        summaries_text = "\n".join(f"- {s}" for s in cluster_summaries)
        prompt = (
            "Synthesize a new memory that captures the essence of "
            "these related experiences:\n"
            f"{summaries_text}\n\n"
            "Write 2-3 sentences that blend the common themes into "
            "a novel insight.\n"
            "Output only the synthesis - no explanation."
        )

        try:
            from nima_core.llm_client import llm_complete

            return llm_complete(prompt, max_tokens=150)
        except ImportError:
            logger.debug("llm_client not available for dream generation.")
            return None
        except Exception as exc:
            logger.debug("Dream text generation failed: %s", exc)
            return None
