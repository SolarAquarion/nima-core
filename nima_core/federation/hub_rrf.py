"""Multi-signal RRF retrieval fusion for the PostgreSQL federation hub.

Brings hub retrieval closer to parity with the leaf's RRF stack. Fuses three
signals with reciprocal rank fusion (reused from
``nima_core.cognition.rrf_retriever``):

  1. ``vector``   — pgvector cosine similarity (weight 1.0)
  2. ``keyword``  — Postgres ``to_tsvector`` / ``websearch_to_tsquery``
                    BM25-ish rank via ``ts_rank`` (weight 0.8)
  3. ``entity``   — Apache AGE ``(Memory)-[:MENTIONS]->(Entity)`` traversal
                    seeded from simple query-token heuristics (weight 0.6)

Every signal is isolated in its own try/except — a failing signal
contributes an empty list (logged at WARNING) rather than blowing up
the whole retrieve path. The caller (``hub_endpoints._retrieve_pg``)
still owns hydration + dedup; this module only ranks hub memory ids.
"""
from __future__ import annotations

import logging
import re
from typing import Iterable, List, Optional, Tuple

from nima_core.cognition.rrf_retriever import reciprocal_rank_fusion
from nima_core.federation import pg_graph, pg_storage
from nima_core.federation.pg_storage import _PGConn

logger = logging.getLogger(__name__)

# Signal weights — module-level constants so operators can tune without
# touching the fusion logic. Matches the relative emphasis used by the
# leaf RRFRetriever defaults (vector dominant, keyword strong, entity
# supplemental).
VECTOR_WEIGHT: float = 1.0
KEYWORD_WEIGHT: float = 0.8
ENTITY_WEIGHT: float = 0.6

# Lightweight stopword list for _extract_query_entities. Deliberately
# small — heavy NLP belongs upstream in the NER pipeline, not in the
# per-request retrieve hot path.
_STOPWORDS = {
    "the", "a", "an", "is", "are", "was", "were", "what", "who",
    "how", "when", "where", "that", "this", "with", "for", "and",
    "or", "in", "on", "at", "to", "of", "do", "did", "have", "has",
}


def _extract_query_entities(query: str) -> List[str]:
    """Best-effort entity token extraction from a natural-language query.

    Splits on non-alphanumerics, drops stopwords, and keeps tokens of
    length >= 4. Lowercased to match how entities are stored in AGE
    (``upsert_entity_vertex`` lowercases + strips names).
    """
    if not query:
        return []
    tokens = re.sub(r"[^a-zA-Z0-9\s]", " ", query).split()
    return [t.lower() for t in tokens if len(t) >= 4 and t.lower() not in _STOPWORDS]


def _vector_signal(
    query: str,
    namespaces: Iterable[str],
    top_k: int,
    query_vec: Optional[List[float]],
) -> List[int]:
    """Return ranked hub memory ids from pgvector cosine similarity."""
    try:
        rows = pg_storage.retrieve_memories_pg(
            query=query,
            namespaces=namespaces,
            top_k=top_k,
            query_vec=query_vec,
        )
        return [r[0] for r in rows]
    except Exception as exc:
        logger.warning("[hub_rrf] vector signal failed: %s", exc)
        return []


def _keyword_signal(
    query: str,
    namespaces: Iterable[str],
    top_k: int,
) -> List[int]:
    """Native Postgres tsvector BM25-ish rank over ``memory_nodes.text``.

    Uses the ``idx_mn_text`` GIN index created in migration 001 and
    ``websearch_to_tsquery`` to accept free-form user input safely
    (quoted phrases, negation, etc.) without caller-side escaping.
    """
    if not query or not query.strip():
        return []
    ns_list = [str(ns) for ns in namespaces if ns]
    if not ns_list:
        return []
    placeholders = ",".join("%s" for _ in ns_list)
    try:
        with _PGConn() as conn:
            cur = conn.cursor()
            try:
                cur.execute(
                    f"SELECT id FROM memory_nodes "
                    f"WHERE namespace IN ({placeholders}) AND is_ghost=0 "
                    f"  AND to_tsvector('english', text) @@ websearch_to_tsquery('english', %s) "
                    f"ORDER BY ts_rank(to_tsvector('english', text), websearch_to_tsquery('english', %s)) DESC "
                    f"LIMIT %s",
                    (*ns_list, query, query, top_k),
                )
                return [r[0] for r in cur.fetchall()]
            finally:
                cur.close()
    except Exception as exc:
        logger.warning("[hub_rrf] keyword signal failed: %s", exc)
        return []


def _entity_signal(
    query: str,
    namespaces: Iterable[str],
    top_k: int,
) -> List[int]:
    """Entity-graph signal: memories mentioning entities that appear in query.

    Pulls top entities in the namespace scope via ``get_entity_mentions``
    and intersects with the query's candidate tokens (case-insensitive
    substring match — entity names are already lowercased in AGE). For
    the matching entities, ``get_memories_by_entity_pg`` traverses
    ``(Memory)-[:MENTIONS]->(Entity)`` and returns hub memory ids.
    """
    candidates = _extract_query_entities(query)
    if not candidates:
        return []
    ns_list = [str(ns) for ns in namespaces if ns]
    if not ns_list:
        return []
    try:
        mentions = pg_graph.get_entity_mentions(ns_list, limit=max(top_k * 4, 20))
    except Exception as exc:
        logger.warning("[hub_rrf] entity mentions lookup failed: %s", exc)
        return []

    candidate_set = set(candidates)
    matched: List[str] = []
    for (name, _etype, _count) in mentions:
        if not name:
            continue
        lname = name.lower()
        if lname in candidate_set or any(c in lname or lname in c for c in candidate_set):
            matched.append(lname)

    if not matched:
        return []

    try:
        return pg_graph.get_memories_by_entity_pg(matched, ns_list, limit=top_k)
    except Exception as exc:
        logger.warning("[hub_rrf] entity memory lookup failed: %s", exc)
        return []


def retrieve_hub_rrf(
    query: str,
    namespaces: set,
    top_k: int = 10,
    query_vec: Optional[List[float]] = None,
) -> List[Tuple[int, float]]:
    """Multi-signal RRF retrieval over the PostgreSQL hub.

    Returns list of ``(hub_memory_id, fused_score)`` tuples sorted
    best-first. Signals that fail contribute empty lists (see
    module docstring) so the hub never hard-fails a retrieve request
    just because one datasource is degraded.
    """
    vector_ids = _vector_signal(query, namespaces, top_k, query_vec)
    keyword_ids = _keyword_signal(query, namespaces, top_k)
    entity_ids = _entity_signal(query, namespaces, top_k)

    ranked_lists: List[List[int]] = [vector_ids, keyword_ids, entity_ids]
    weights: List[float] = [VECTOR_WEIGHT, KEYWORD_WEIGHT, ENTITY_WEIGHT]

    fused = reciprocal_rank_fusion(ranked_lists, weights=weights)
    return fused[:top_k]
