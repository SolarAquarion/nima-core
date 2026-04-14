"""Semantic near-duplicate collapse for federation /retrieve responses.

Pure function — no I/O, no config reads. The hub endpoint layer decides
whether to call this, supplies the threshold, and handles metrics.

The algorithm is O(N^2) over the input window, which is fine because the
caller clamps the window to ~40 rows. We iterate in rank order and, for
each row, compare it to every already-accepted winner. A row that
clears the cosine threshold against any winner is merged into that
winner (bumping duplicate_count, appending origin_node). Otherwise it
becomes a new winner.

Fail-open: if a row has no embedding, or a malformed blob, or any
per-pair comparison raises, the row passes through as its own winner.
Dedup should never reduce recall below the current behavior.
"""
from __future__ import annotations

from typing import Dict, List, Optional

try:
    import numpy as np
    _HAS_NUMPY = True
except ImportError:  # pragma: no cover — numpy is a hard dep elsewhere
    _HAS_NUMPY = False

from nima_core.federation.hub_endpoints import RetrieveResult


def _cosine(a: bytes, b: bytes) -> float:
    """Cosine similarity between two float32 blobs. Returns 0.0 on error.

    Mirrors ``nima_core.darwinism._cosine_similarity`` so both code paths
    treat malformed blobs identically.
    """
    if not _HAS_NUMPY or not a or not b:
        return 0.0
    try:
        n_a = len(a) // 4
        n_b = len(b) // 4
        if n_a != n_b or n_a == 0:
            return 0.0
        va = np.frombuffer(a, dtype=np.float32)
        vb = np.frombuffer(b, dtype=np.float32)
        norm_a = float(np.linalg.norm(va))
        norm_b = float(np.linalg.norm(vb))
        if norm_a == 0.0 or norm_b == 0.0:
            return 0.0
        return float(np.dot(va, vb) / (norm_a * norm_b))
    except Exception:
        return 0.0


def collapse_near_duplicates(
    results: List[RetrieveResult],
    embeddings: Dict[int, Optional[bytes]],
    threshold: float,
) -> List[RetrieveResult]:
    """Collapse near-duplicate results in rank order.

    Args:
        results: Ranked RetrieveResult list (highest score first).
        embeddings: Mapping from result.id to the row's float32 embedding
            blob. Missing keys or ``None`` values are treated as
            "no embedding available" and the row passes through.
        threshold: Cosine similarity at or above which two rows are
            considered duplicates.

    Returns:
        A new list of RetrieveResults preserving the input rank order.
        Merged rows have ``duplicate_count`` bumped on the winner and
        their ``origin_node`` appended to the winner's
        ``duplicate_origins``.
    """
    if not results:
        return []

    winners: List[RetrieveResult] = []
    winner_embeddings: List[Optional[bytes]] = []

    for row in results:
        row_emb = embeddings.get(row.id)
        merged = False
        if row_emb:
            for idx, w_emb in enumerate(winner_embeddings):
                if not w_emb:
                    continue
                if _cosine(row_emb, w_emb) >= threshold:
                    winner = winners[idx]
                    winner.duplicate_count += 1
                    if row.origin_node:
                        winner.duplicate_origins.append(row.origin_node)
                    merged = True
                    break
        if not merged:
            # Make a defensive copy so the caller's input list is not
            # mutated when we bump duplicate_count on winners later.
            winners.append(
                RetrieveResult(
                    id=row.id,
                    text=row.text,
                    score=row.score,
                    origin_node=row.origin_node,
                    duplicate_count=1,
                    duplicate_origins=[],
                )
            )
            winner_embeddings.append(row_emb)

    return winners
