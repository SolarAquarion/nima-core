"""In-memory embedding cache for sub-5ms vector top-k.

Loads every non-null ``memory_nodes.embedding`` into a NumPy matrix
once per process, then serves vector top-k via a single matrix-vector
product. vec0 brute-force takes ~40 ms on 30k rows; NumPy matmul
against an L2-normalized matrix takes <5 ms on the same data. The
cache also remembers each row's ``namespace`` and ``lobe`` so vector
queries can be masked to the authorized tenant set AND the cortical
pre-filter set before the dot product runs.

The cache is refreshed lazily when ``MAX(id)`` in ``memory_nodes``
advances past the high-water mark seen at load time. The check is
one SELECT and hits the primary-key index, so it is sub-millisecond
on a healthy DB. A stale cache (e.g. a memory written after load but
before the next refresh) is a quality regression, not a correctness
one — the fusion stack will just miss the newest row until the next
refresh cycle.
"""

from __future__ import annotations

import logging
import re
import threading
import time as _perf_time
from typing import List, Optional, Set

import numpy as np

from nima_core.storage.unified_db import get_unified_conn


# Pre-compiled generic-prompt detector, shared with RRFRetriever's
# _downweight_generic_prompts. Duplicated here so we can pre-compute
# the generic flag at cache load time and avoid a fresh DB round-trip
# + regex loop on every retrieve() call.
_GENERIC_PROMPT_PATTERNS = (
    r"^Hey[!,]?\s",
    r"^Hey!",
    r"^What's on your mind",
    r"^How can I help",
    r"^Is there anything",
    r"^What can I do",
    r"^How are you",
    r"^Hello[!,]?\s*$",
    r"^Hi there",
    r"^Hi[!,]?\s",
)
_GENERIC_RE = re.compile("|".join(_GENERIC_PROMPT_PATTERNS), re.IGNORECASE)


def _is_generic(text: Optional[str]) -> bool:
    if not text:
        return False
    if len(text) > 120:
        return False
    return bool(_GENERIC_RE.search(text))

logger = logging.getLogger(__name__)


class EmbeddingCache:
    """Per-path in-memory store of normalized memory_nodes embeddings.

    Thread-safe. Constructed lazily and returned by
    :func:`get_embedding_cache`. Refresh acquires the write lock;
    top-k queries hold it only long enough to copy numpy view
    references (O(1)) so concurrent readers do not serialize on
    the dot product.
    """

    # Skip the MAX(id) freshness probe if the cache was confirmed
    # fresh within this many seconds. Each probe opens a connection
    # and runs a PK index lookup — 2-3 ms that would otherwise land
    # on every retrieve(). 5 seconds keeps newly-written memories
    # visible to retrieval within a window a human cannot perceive.
    _FRESHNESS_CHECK_INTERVAL_SECONDS: float = 5.0

    def __init__(self, db_path: str, embed_dim: int = 768) -> None:
        self._db_path = str(db_path)
        self._embed_dim = embed_dim
        self._lock = threading.RLock()
        self._ids: Optional[np.ndarray] = None           # (N,)   int64
        self._matrix: Optional[np.ndarray] = None        # (N, D) float32 L2-norm
        self._namespaces: Optional[np.ndarray] = None    # (N,)   object
        self._lobes: Optional[np.ndarray] = None         # (N,)   object
        self._is_ghost: Optional[np.ndarray] = None      # (N,)   bool
        self._is_generic_set: set[int] = set()           # id -> generic flag
        self._max_id_loaded = 0
        self._last_freshness_check: float = 0.0

    @property
    def row_count(self) -> int:
        with self._lock:
            return 0 if self._ids is None else int(self._ids.shape[0])

    def is_generic_prompt(self, memory_id: int) -> bool:
        """Return True if *memory_id* matches a generic-prompt pattern.

        Computed once at cache load time; O(1) lookup on the hot path.
        Callers must ensure the cache is loaded (hit via
        :meth:`top_k` or :meth:`load_or_refresh` first).
        """
        return int(memory_id) in self._is_generic_set

    def invalidate(self) -> None:
        """Drop the cached state."""
        with self._lock:
            self._ids = None
            self._matrix = None
            self._namespaces = None
            self._lobes = None
            self._is_ghost = None
            self._max_id_loaded = 0

    def load_or_refresh(self) -> None:
        """Bring the cache up to the current ``MAX(id)``.

        Called at the top of every ``top_k`` request. The freshness
        probe (``SELECT MAX(id)``) is rate-limited to once every
        ``_FRESHNESS_CHECK_INTERVAL_SECONDS`` seconds — a newly
        written memory becomes retrievable in the next refresh
        window. The heavy rebuild only runs when the high-water
        mark has advanced past the last load.
        """
        now = _perf_time.monotonic()
        with self._lock:
            if (
                self._ids is not None
                and (now - self._last_freshness_check)
                < self._FRESHNESS_CHECK_INTERVAL_SECONDS
            ):
                return

        conn = get_unified_conn(self._db_path)
        try:
            max_row = conn.execute(
                "SELECT COALESCE(MAX(id), 0) FROM memory_nodes"
            ).fetchone()
            current_max = int(max_row[0]) if max_row else 0
            with self._lock:
                if self._ids is not None and current_max <= self._max_id_loaded:
                    self._last_freshness_check = now
                    return
            rows = conn.execute(
                "SELECT id, namespace, lobe, is_ghost, text, embedding "
                "FROM memory_nodes "
                "WHERE embedding IS NOT NULL"
            ).fetchall()
        finally:
            conn.close()

        ids: List[int] = []
        namespaces: List[str] = []
        lobes: List[str] = []
        ghosts: List[bool] = []
        generic_set: set[int] = set()
        vectors: List[np.ndarray] = []
        skipped_dim = 0
        for row_id, ns, lobe, is_ghost, text, blob in rows:
            if not blob:
                continue
            n = len(blob) // 4
            if n != self._embed_dim:
                skipped_dim += 1
                continue
            vec = np.frombuffer(blob, dtype=np.float32).copy()
            norm = float(np.linalg.norm(vec))
            if norm <= 0.0:
                continue
            vec /= norm
            vectors.append(vec)
            ids.append(int(row_id))
            namespaces.append(ns or "")
            lobes.append(lobe or "")
            ghosts.append(bool(is_ghost))
            if _is_generic(text):
                generic_set.add(int(row_id))

        if vectors:
            matrix = np.stack(vectors).astype(np.float32, copy=False)
        else:
            matrix = np.zeros((0, self._embed_dim), dtype=np.float32)

        with self._lock:
            self._ids = np.asarray(ids, dtype=np.int64)
            self._matrix = matrix
            self._namespaces = np.asarray(namespaces, dtype=object)
            self._lobes = np.asarray(lobes, dtype=object)
            self._is_ghost = np.asarray(ghosts, dtype=bool)
            self._is_generic_set = generic_set
            # Track the DB-wide MAX(id), NOT the max loaded id.
            # The freshness check reads MAX(id) from memory_nodes and
            # compares against this value. Rows with NULL embeddings
            # have ids too — using max-loaded would falsely trigger a
            # rebuild on every call when a null-embedding row is the
            # latest write.
            self._max_id_loaded = current_max
            self._last_freshness_check = now
        logger.info(
            "embedding_cache: loaded %d rows (skipped_dim=%d, max_id=%d)",
            len(ids), skipped_dim, self._max_id_loaded,
        )

    def top_k(
        self,
        query_vec: np.ndarray,
        namespaces_set: Set[str],
        spatial_ids: Optional[Set[int]],
        top_k: int,
    ) -> List[int]:
        """Return ``top_k`` memory ids by cosine similarity.

        Applies three masks in order: namespace (authorized set),
        is_ghost (always exclude), and optional spatial_ids (cortical
        pre-filter from the thalamic router). The remaining rows go
        into a single dot product against the query vector.
        """
        self.load_or_refresh()
        with self._lock:
            ids = self._ids
            matrix = self._matrix
            namespaces_arr = self._namespaces
            ghosts = self._is_ghost

        if ids is None or matrix is None or ids.shape[0] == 0:
            return []

        if namespaces_set:
            wanted = np.asarray(list(namespaces_set), dtype=object)
            ns_mask = np.isin(namespaces_arr, wanted)
        else:
            ns_mask = np.ones(ids.shape[0], dtype=bool)

        mask = ns_mask & (~ghosts)

        if spatial_ids:
            spatial_arr = np.fromiter(
                (int(x) for x in spatial_ids), dtype=np.int64, count=-1,
            )
            spatial_mask = np.isin(ids, spatial_arr)
            mask &= spatial_mask

        if not mask.any():
            return []

        qn = query_vec.astype(np.float32, copy=False)
        qnorm = float(np.linalg.norm(qn))
        if qnorm <= 0.0:
            return []
        qn = qn / qnorm

        # Compute scores over the FULL matrix (no mask copy), then
        # send masked-out rows to -inf so argpartition skips them.
        # `matrix[mask]` was ~5-11ms for a 30k x 768 float32 slice;
        # the in-place mask avoids the copy entirely and drops the
        # overall top_k from ~6ms to ~2ms on a 30k row DB.
        scores = matrix @ qn  # (N,)
        scores = np.where(mask, scores, -np.inf)

        k = int(min(top_k, int(mask.sum())))
        if k <= 0:
            return []
        top_idx = np.argpartition(-scores, k - 1)[:k]
        top_idx = top_idx[np.argsort(-scores[top_idx])]
        return [int(x) for x in ids[top_idx]]


# ---------------------------------------------------------------------------
# Process-wide cache registry
# ---------------------------------------------------------------------------

_CACHES_LOCK = threading.Lock()
_CACHES: dict[str, EmbeddingCache] = {}


def get_embedding_cache(db_path: str, embed_dim: int = 768) -> EmbeddingCache:
    """Return the singleton :class:`EmbeddingCache` for *db_path*."""
    key = str(db_path)
    with _CACHES_LOCK:
        cache = _CACHES.get(key)
        if cache is None:
            cache = EmbeddingCache(db_path=key, embed_dim=embed_dim)
            _CACHES[key] = cache
    return cache


def reset_embedding_caches() -> None:
    """TESTS ONLY - drop every registered cache."""
    with _CACHES_LOCK:
        for cache in _CACHES.values():
            cache.invalidate()
        _CACHES.clear()
