"""
SOMNI-NIMA Uncertainty Scorer
=============================
Computes per-memory uncertainty from 5 signals, enabling selective
consolidation of uncertain memories during dream phases.

Inspired by SOMNI's Shannon entropy over softmax logits, translated
to nima-core's embedding/graph/recall architecture.

Usage:
    scorer = UncertaintyScorer(db_path)
    scores = scorer.score_all()
    selected = scorer.select_for_consolidation(scores)
    scorer.persist_scores(scores)

CLI:
    python -m nima_core.dream.uncertainty_scorer score [--limit 2000] [--persist]
    python -m nima_core.dream.uncertainty_scorer stats
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import statistics
import time
from typing import Dict, List, Optional

from nima_core.storage.open import open_nima_db
from nima_core.config import (
    NIMA_DB_PATH,
    SOMNI_CONSOLIDATION_PERCENTILE,
    SOMNI_K_NEIGHBORS,
    SOMNI_VOLATILITY_WINDOW_HOURS,
    SOMNI_W_DRIFT,
    SOMNI_W_HEBBIAN,
    SOMNI_W_ISOLATION,
    SOMNI_W_RECALL,
    SOMNI_W_VOLATILITY,
)
from nima_core.embeddings import bytes_to_embedding, cosine_similarity
from nima_core.logging_config import get_logger

logger = get_logger("uncertainty_scorer")

# Panksepp affect dimensions expected in affect_json
_PANKSEPP_KEYS = ("SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY")


def _sigmoid(x: float) -> float:
    """Steep sigmoid centred at 0.5: 1 / (1 + exp(-5*(x-0.5)))."""
    clamped = max(-10.0, min(10.0, -5.0 * (x - 0.5)))
    return 1.0 / (1.0 + math.exp(clamped))


def _clamp01(v: float) -> float:
    return max(0.0, min(1.0, v))


def _parse_affect_vector(affect_json: Optional[str]) -> Optional[List[float]]:
    """Extract 7-dim Panksepp vector from affect_json string."""
    if not affect_json:
        return None
    try:
        data = json.loads(affect_json)
    except (json.JSONDecodeError, TypeError):
        return None
    if isinstance(data, dict):
        vec = [float(data.get(k, 0.0)) for k in _PANKSEPP_KEYS]
        return vec
    return None


class UncertaintyScorer:
    """Compute per-memory uncertainty from 5 orthogonal signals."""

    def __init__(
        self,
        db_path: Optional[str] = None,
        k_neighbors: Optional[int] = None,
    ):
        self.db_path = str(db_path) if db_path else str(NIMA_DB_PATH)
        self.k_neighbors = k_neighbors if k_neighbors is not None else SOMNI_K_NEIGHBORS

        # Load weights from config
        self.w_isolation = SOMNI_W_ISOLATION
        self.w_recall = SOMNI_W_RECALL
        self.w_hebbian = SOMNI_W_HEBBIAN
        self.w_volatility = SOMNI_W_VOLATILITY
        self.w_drift = SOMNI_W_DRIFT

    # ── Main entry point ─────────────────────────────────────────────────

    def score_all(self, limit: int = 2000) -> List[Dict]:
        """Score up to *limit* non-ghost memories and return uncertainty dicts.

        Returns:
            List of ``{id, uncertainty, isolation, recall, hebbian, volatility, drift}``
        """
        conn = open_nima_db(self.db_path)
        try:
            rows = conn.execute(
                """
                SELECT id, embedding, timestamp, layer, strength,
                       COALESCE(uncertainty, 0.5) as uncertainty,
                       COALESCE(neighbor_mean_sim, 0.0) as neighbor_mean_sim,
                       affect_json, last_accessed, consolidation_epoch
                FROM memory_nodes
                WHERE COALESCE(is_ghost, 0) = 0 AND embedding IS NOT NULL
                ORDER BY
                  CASE WHEN COALESCE(consolidation_epoch, 0) = 0 THEN 0 ELSE 1 END,
                  COALESCE(uncertainty, 0.5) DESC,
                  id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

            if not rows:
                logger.info("No eligible memories found for scoring.")
                return []

            # Build column name mapping
            col_names = [
                "id", "embedding", "timestamp", "layer", "strength",
                "uncertainty", "neighbor_mean_sim", "affect_json",
                "last_accessed", "consolidation_epoch",
            ]
            memories = [dict(zip(col_names, row)) for row in rows]

            # Pre-decode all embeddings once
            embeddings: Dict[int, List[float]] = {}
            for mem in memories:
                try:
                    embeddings[mem["id"]] = bytes_to_embedding(mem["embedding"])
                except Exception:
                    pass  # skip memories with corrupt embeddings

            # Filter to memories with valid embeddings
            memories = [m for m in memories if m["id"] in embeddings]
            if not memories:
                logger.info("No memories with valid embeddings found.")
                return []

            # Pre-compute pairwise similarities for isolation + drift
            # For each memory, store sorted list of sim values (descending)
            ids = list(embeddings.keys())
            neighbor_sims: Dict[int, List[float]] = {mid: [] for mid in ids}

            try:
                import numpy as np
                matrix = np.array(
                    [embeddings[mid] for mid in ids], dtype=np.float32
                )  # n × d
                norms = np.linalg.norm(matrix, axis=1, keepdims=True)
                norms = np.where(norms < 1e-8, 1e-8, norms)
                normalized = matrix / norms
                sim_matrix = normalized @ normalized.T  # n × n, O(n²) in BLAS
                np.fill_diagonal(sim_matrix, 0.0)
                for i, mid in enumerate(ids):
                    row = sim_matrix[i]
                    # np.sort is C-layer; reverse with [::-1] to get descending
                    neighbor_sims[mid] = np.sort(row)[::-1].tolist()
            except Exception:
                # numpy absent or failed — reset and use O(n²) Python loop
                neighbor_sims = {mid: [] for mid in ids}
                for i in range(len(ids)):
                    for j in range(i + 1, len(ids)):
                        sim = cosine_similarity(
                            embeddings[ids[i]], embeddings[ids[j]]
                        )
                        neighbor_sims[ids[i]].append(sim)
                        neighbor_sims[ids[j]].append(sim)
                # Sort descending for easy top-k extraction
                for mid in neighbor_sims:
                    neighbor_sims[mid].sort(reverse=True)

            # Pre-build affects lookup: {id: affect_json}
            affects_by_ts: Dict[int, Dict] = {}
            for mem in memories:
                affects_by_ts[mem["id"]] = {
                    "timestamp": mem["timestamp"],
                    "affect_json": mem["affect_json"],
                }

            # Compute all 5 signals per memory
            results: List[Dict] = []

            for mem in memories:
                mid = mem["id"]

                # 1. Isolation
                iso = self._score_isolation_from_sims(
                    neighbor_sims.get(mid, [])
                )

                # 2. Recall
                rec = self.score_recall(
                    mem["last_accessed"],
                    mem["timestamp"],
                    mem["strength"] or 0.0,
                )

                # 3. Hebbian
                heb = self.score_hebbian(mid, conn)

                # 4. Volatility
                vol = self._score_volatility_batch(
                    mid, mem["timestamp"], memories
                )

                # 5. Drift — compute current mean sim, compare to stored
                top_k = neighbor_sims.get(mid, [])[:self.k_neighbors]
                current_mean_sim = (
                    sum(top_k) / len(top_k) if top_k else 0.0
                )
                dri = self.score_drift(
                    current_mean_sim, mem["neighbor_mean_sim"]
                )

                # Composite
                uncertainty = _clamp01(
                    self.w_isolation * iso
                    + self.w_recall * rec
                    + self.w_hebbian * heb
                    + self.w_volatility * vol
                    + self.w_drift * dri
                )

                results.append(
                    {
                        "id": mid,
                        "uncertainty": uncertainty,
                        "isolation": iso,
                        "recall": rec,
                        "hebbian": heb,
                        "volatility": vol,
                        "drift": dri,
                        "_neighbor_mean_sim": current_mean_sim,
                    }
                )

            logger.info(
                "Scored %d memories. Mean uncertainty=%.3f",
                len(results),
                statistics.mean(r["uncertainty"] for r in results) if results else 0.0,
            )
            return results
        finally:
            conn.close()

    # ── Individual signal scorers ────────────────────────────────────────

    def _score_isolation_from_sims(self, sorted_sims: List[float]) -> float:
        """Compute isolation from pre-sorted descending similarity list."""
        top_k = sorted_sims[: self.k_neighbors]
        if len(top_k) < self.k_neighbors:
            return 0.5  # insufficient neighbors — unknown
        mean_sim = sum(top_k) / len(top_k)
        return _clamp01(1.0 - mean_sim)

    def score_isolation(
        self,
        node_id: int,
        embedding_bytes: bytes,
        all_embeddings: Dict[int, List[float]],
    ) -> float:
        """Compute isolation score for a single memory against all others."""
        try:
            vec = bytes_to_embedding(embedding_bytes)
        except Exception:
            return 0.5

        sims: List[float] = []
        for other_id, other_vec in all_embeddings.items():
            if other_id == node_id:
                continue
            sims.append(cosine_similarity(vec, other_vec))

        sims.sort(reverse=True)
        top_k = sims[: self.k_neighbors]
        if len(top_k) < self.k_neighbors:
            return 0.5
        return _clamp01(1.0 - sum(top_k) / len(top_k))

    def score_recall(
        self,
        last_accessed: Optional[int],
        timestamp_ms: Optional[int],
        strength: float,
    ) -> float:
        """Recall-based uncertainty: old never-recalled memories are uncertain."""
        now_ms = int(time.time() * 1000)
        ts = timestamp_ms if timestamp_ms is not None else now_ms
        age_days = (now_ms - ts) / 86_400_000.0

        if last_accessed is None or last_accessed == 0:
            if age_days > 7:
                return 0.8
            return 0.4

        if strength == 0.0:
            return 0.0
        recall_indicator = min(1.0, strength)
        age_factor = min(1.0, age_days / 30.0)
        return _clamp01(_sigmoid(-recall_indicator + age_factor))

    def score_hebbian(self, node_id: int, conn: sqlite3.Connection) -> float:
        """Hebbian connectivity uncertainty: weakly connected = uncertain."""
        try:
            row = conn.execute(
                "SELECT COALESCE(SUM(weight), 0) FROM hebbian_edges "
                "WHERE node_a = ? OR node_b = ?",
                (node_id, node_id),
            ).fetchone()
            total_weight = row[0] if row else 0.0
        except sqlite3.OperationalError:
            # hebbian_edges table may not exist yet
            return 0.5
        return _clamp01(1.0 - min(1.0, total_weight / 2.0))

    def score_volatility(
        self,
        node_id: int,
        timestamp_ms: int,
        all_affects: Dict[int, Dict],
    ) -> float:
        """Affect volatility: emotionally unstable periods produce uncertain memories."""
        return self._score_volatility_batch(node_id, timestamp_ms, [
            {"id": k, "timestamp": v["timestamp"], "affect_json": v["affect_json"]}
            for k, v in all_affects.items()
        ])

    def _score_volatility_batch(
        self,
        node_id: int,
        timestamp_ms: Optional[int],
        memories: List[Dict],
    ) -> float:
        """Compute affect volatility within a time window."""
        if timestamp_ms is None:
            return 0.3

        window_ms = int(SOMNI_VOLATILITY_WINDOW_HOURS * 3_600_000)
        lo = timestamp_ms - window_ms
        hi = timestamp_ms + window_ms

        # Collect affect vectors from neighbours in window
        neighbor_vecs: List[List[float]] = []
        for mem in memories:
            if mem["id"] == node_id:
                continue
            ts = mem.get("timestamp")
            if ts is None or ts < lo or ts > hi:
                continue
            vec = _parse_affect_vector(mem.get("affect_json"))
            if vec is not None:
                neighbor_vecs.append(vec)

        if len(neighbor_vecs) < 2:
            return 0.3  # default when insufficient data

        # Mean pairwise L1 distance
        total_dist = 0.0
        n_pairs = 0
        for i in range(len(neighbor_vecs)):
            for j in range(i + 1, len(neighbor_vecs)):
                l1 = sum(
                    abs(a - b) for a, b in zip(neighbor_vecs[i], neighbor_vecs[j])
                )
                total_dist += l1
                n_pairs += 1

        if n_pairs == 0:
            return 0.3
        variance = total_dist / n_pairs
        return _clamp01(variance / 0.6)

    def score_drift(
        self, current_mean_sim: float, stored_mean_sim: Optional[float]
    ) -> float:
        """Embedding drift: neighbourhood shift since last consolidation."""
        if stored_mean_sim is None or stored_mean_sim == 0.0:
            return 0.3  # no baseline
        return _clamp01(abs(current_mean_sim - stored_mean_sim))

    # ── Selection + persistence ──────────────────────────────────────────

    def select_for_consolidation(
        self,
        scores: List[Dict],
        percentile: Optional[float] = None,
    ) -> List[int]:
        """Return memory IDs in the top *percentile* by uncertainty."""
        if not scores:
            return []
        pct = percentile if percentile is not None else SOMNI_CONSOLIDATION_PERCENTILE
        sorted_scores = sorted(scores, key=lambda s: s["uncertainty"], reverse=True)
        threshold_idx = max(1, int(len(sorted_scores) * pct))
        return [s["id"] for s in sorted_scores[:threshold_idx]]

    def persist_scores(
        self,
        scores: List[Dict],
        conn: Optional[sqlite3.Connection] = None,
    ) -> int:
        """Write uncertainty and neighbor_mean_sim back to memory_nodes.

        Returns count of rows updated.
        """
        if not scores:
            return 0

        own_conn = conn is None
        if own_conn:
            conn = open_nima_db(self.db_path)

        try:
            updates = [
                (s["uncertainty"], s.get("_neighbor_mean_sim", 0.0), s["id"])
                for s in scores
            ]
            # NOTE: this site is NOT a candidate for batch_writer
            # chunked commits. ``neighbor_mean_sim`` is the stored
            # baseline that drift is computed against; if a partial-
            # failure run committed updates for chunks 1..k and then
            # crashed, re-running would compute drift against the
            # NEW baseline (zero drift) for those rows — silently
            # suppressing legitimate uncertainty signals. Keep the
            # single-transaction ``with_writer_lock`` semantics so
            # partial work is rolled back and retries get full signal.
            from nima_core.storage.db_health import with_writer_lock
            with with_writer_lock(db_path=str(self.db_path)):
                conn.executemany(
                    "UPDATE memory_nodes SET uncertainty = ?, neighbor_mean_sim = ? WHERE id = ?",
                    updates,
                )
                conn.commit()
            logger.info("Persisted uncertainty scores for %d memories.", len(updates))
            return len(updates)
        finally:
            if own_conn:
                conn.close()

    # ── CLI helpers ──────────────────────────────────────────────────────

    def print_stats_from_db(self) -> None:
        """Query and print current uncertainty distribution from DB."""
        conn = open_nima_db(self.db_path)
        try:
            rows = conn.execute(
                "SELECT uncertainty FROM memory_nodes "
                "WHERE uncertainty IS NOT NULL AND COALESCE(is_ghost, 0) = 0"
            ).fetchall()
            if not rows:
                print("No scored memories found in database.")
                return

            vals = [r[0] for r in rows]
            vals.sort()
            n = len(vals)
            print(f"Uncertainty distribution ({n} memories):")
            print(f"  Mean:   {statistics.mean(vals):.4f}")
            print(f"  Median: {statistics.median(vals):.4f}")
            if n > 1:
                print(f"  StdDev: {statistics.stdev(vals):.4f}")
            print(f"  Min:    {vals[0]:.4f}")
            print(f"  Max:    {vals[-1]:.4f}")
            # Percentiles
            for p in (10, 25, 50, 75, 90):
                idx = min(int(n * p / 100), n - 1)
                print(f"  P{p:02d}:    {vals[idx]:.4f}")
        finally:
            conn.close()


def _print_score_summary(scores: List[Dict]) -> None:
    """Print summary statistics for a scoring run."""
    if not scores:
        print("No memories scored.")
        return

    vals = [s["uncertainty"] for s in scores]
    vals.sort()
    n = len(vals)
    print(f"\nScored {n} memories:")
    print(f"  Mean:   {statistics.mean(vals):.4f}")
    print(f"  Median: {statistics.median(vals):.4f}")
    if n > 1:
        print(f"  StdDev: {statistics.stdev(vals):.4f}")
    print(f"  Min:    {vals[0]:.4f}")
    print(f"  Max:    {vals[-1]:.4f}")
    for p in (10, 25, 50, 75, 90):
        idx = min(int(n * p / 100), n - 1)
        print(f"  P{p:02d}:    {vals[idx]:.4f}")

    # Per-signal breakdown
    for signal in ("isolation", "recall", "hebbian", "volatility", "drift"):
        sv = [s[signal] for s in scores]
        print(f"  {signal:>10s}: mean={statistics.mean(sv):.3f}  "
              f"min={min(sv):.3f}  max={max(sv):.3f}")


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="SOMNI-NIMA Uncertainty Scorer",
        prog="python -m nima_core.dream.uncertainty_scorer",
    )
    sub = parser.add_subparsers(dest="command")

    # score command
    score_p = sub.add_parser("score", help="Score memories and show stats")
    score_p.add_argument("--limit", type=int, default=2000, help="Max memories to score")
    score_p.add_argument("--persist", action="store_true", help="Write scores to DB")
    score_p.add_argument("--db", type=str, default=None, help="Override DB path")

    # stats command
    stats_p = sub.add_parser("stats", help="Show current uncertainty distribution from DB")
    stats_p.add_argument("--db", type=str, default=None, help="Override DB path")

    args = parser.parse_args()

    if args.command == "score":
        scorer = UncertaintyScorer(db_path=args.db)
        scores = scorer.score_all(limit=args.limit)
        _print_score_summary(scores)
        if args.persist and scores:
            count = scorer.persist_scores(scores)
            print(f"\nPersisted {count} scores to database.")
    elif args.command == "stats":
        scorer = UncertaintyScorer(db_path=args.db)
        scorer.print_stats_from_db()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
