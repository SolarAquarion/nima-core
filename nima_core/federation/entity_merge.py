"""AGE-graph entity-merge primitives for the hub entity resolver.

Merging an alias Entity into a canonical Entity means:

  1. Re-point every inbound and outbound edge from the alias to the
     canonical via ``MERGE`` (to preserve idempotency and collapse
     duplicates), then ``DELETE`` the original edge.
  2. Append the alias name to the canonical's ``aliases`` property so
     downstream queries retain history of the merge.
  3. ``DETACH DELETE`` the alias vertex.

All steps run inside a single AGE transaction on a caller-supplied
connection so the merge is atomic. Callers are responsible for
committing (or rolling back) the transaction; this module only executes
cypher statements and leaves transaction control to the worker.

AGE does not parameterize edge labels, so per-label statements are
generated for each distinct ``type(r)`` discovered on the alias. Labels
are re-sanitized with :func:`pg_graph._sanitize_relation_label` before
interpolation so no attacker-controlled text reaches the SQL string.
"""
from __future__ import annotations

import json
import logging
from typing import List

from nima_core.federation.pg_graph import (
    NIMA_HUB_GRAPH_NAME,
    _age_cursor,
    _sanitize_relation_label,
)

logger = logging.getLogger(__name__)


def _fetch_edge_labels(conn, alias_name: str, alias_type: str) -> List[str]:
    """Return the distinct edge labels attached to the alias vertex."""
    params = {
        "alias_name": str(alias_name).lower().strip(),
        "alias_type": str(alias_type or "Entity").strip(),
    }
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (a:Entity {{name: $alias_name, entity_type: $alias_type}})-[r]-()
            RETURN DISTINCT type(r) AS label
        $$, %s) AS (label agtype)
    """
    labels: List[str] = []
    with _age_cursor(conn) as cur:
        cur.execute(query, (json.dumps(params),))
        for row in cur.fetchall():
            raw = row[0]
            if raw is None:
                continue
            text = str(raw)
            # Strip agtype decoration + surrounding quotes.
            if "::" in text:
                text = text.rsplit("::", 1)[0]
            text = text.strip().strip('"')
            if text:
                labels.append(text)
    return labels


def _repoint_outbound(
    conn,
    label: str,
    alias_name: str,
    alias_type: str,
    canonical_name: str,
    canonical_type: str,
) -> None:
    """Re-point all ``(alias)-[:LABEL]->(x)`` edges to ``(canonical)``."""
    safe = _sanitize_relation_label(label)
    params = {
        "an": alias_name,
        "at": alias_type,
        "cn": canonical_name,
        "ct": canonical_type,
    }
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (a:Entity {{name: $an, entity_type: $at}})-[r:{safe}]->(x)
            MATCH (c:Entity {{name: $cn, entity_type: $ct}})
            MERGE (c)-[r2:{safe}]->(x)
            SET r2 = properties(r)
            DELETE r
            RETURN count(r2)
        $$, %s) AS (result agtype)
    """
    with _age_cursor(conn) as cur:
        cur.execute(query, (json.dumps(params),))
        cur.fetchall()


def _repoint_inbound(
    conn,
    label: str,
    alias_name: str,
    alias_type: str,
    canonical_name: str,
    canonical_type: str,
) -> None:
    """Re-point all ``(x)-[:LABEL]->(alias)`` edges to ``(canonical)``."""
    safe = _sanitize_relation_label(label)
    params = {
        "an": alias_name,
        "at": alias_type,
        "cn": canonical_name,
        "ct": canonical_type,
    }
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (x)-[r:{safe}]->(a:Entity {{name: $an, entity_type: $at}})
            MATCH (c:Entity {{name: $cn, entity_type: $ct}})
            MERGE (x)-[r2:{safe}]->(c)
            SET r2 = properties(r)
            DELETE r
            RETURN count(r2)
        $$, %s) AS (result agtype)
    """
    with _age_cursor(conn) as cur:
        cur.execute(query, (json.dumps(params),))
        cur.fetchall()


def _append_alias(
    conn,
    alias_name: str,
    canonical_name: str,
    canonical_type: str,
) -> None:
    """Append ``alias_name`` to canonical's ``aliases`` list property."""
    params = {
        "an": alias_name,
        "cn": canonical_name,
        "ct": canonical_type,
    }
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (c:Entity {{name: $cn, entity_type: $ct}})
            SET c.aliases = CASE
                WHEN $an IN coalesce(c.aliases, [])
                THEN coalesce(c.aliases, [])
                ELSE coalesce(c.aliases, []) + [$an]
            END
            RETURN c
        $$, %s) AS (result agtype)
    """
    with _age_cursor(conn) as cur:
        cur.execute(query, (json.dumps(params),))
        cur.fetchall()


def _canonical_exists(conn, canonical_name: str, canonical_type: str) -> bool:
    """Return True if an Entity vertex with these properties exists in the graph."""
    params = {
        "canonical_name": str(canonical_name).lower().strip(),
        "canonical_type": str(canonical_type or "Entity").strip(),
    }
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (c:Entity {{name: $canonical_name, entity_type: $canonical_type}})
            RETURN count(c) AS cnt
        $$, %s) AS (cnt agtype)
    """
    with _age_cursor(conn) as cur:
        cur.execute(query, (json.dumps(params),))
        row = cur.fetchone()
    if not row:
        return False
    raw = str(row[0])
    if "::" in raw:
        raw = raw.rsplit("::", 1)[0]
    try:
        return int(raw.strip()) > 0
    except (ValueError, TypeError):
        return False


def _alias_exists(conn, alias_name: str, alias_type: str) -> bool:
    """Return True if an Entity vertex with these properties exists in the graph."""
    params = {
        "alias_name": str(alias_name).lower().strip(),
        "alias_type": str(alias_type or "Entity").strip(),
    }
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (a:Entity {{name: $alias_name, entity_type: $alias_type}})
            RETURN count(a) AS cnt
        $$, %s) AS (cnt agtype)
    """
    with _age_cursor(conn) as cur:
        cur.execute(query, (json.dumps(params),))
        row = cur.fetchone()
    if not row:
        return False
    raw = str(row[0])
    if "::" in raw:
        raw = raw.rsplit("::", 1)[0]
    try:
        return int(raw.strip()) > 0
    except (ValueError, TypeError):
        return False


def _delete_alias(conn, alias_name: str, alias_type: str) -> None:
    """DETACH DELETE the alias vertex (no-op if already gone)."""
    params = {"an": alias_name, "at": alias_type}
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (a:Entity {{name: $an, entity_type: $at}})
            DETACH DELETE a
        $$, %s) AS (result agtype)
    """
    with _age_cursor(conn) as cur:
        cur.execute(query, (json.dumps(params),))
        cur.fetchall()


def merge_entities(
    conn,
    alias_name: str,
    alias_type: str,
    canonical_name: str,
    canonical_type: str,
) -> bool:
    """Re-point every edge from alias Entity to canonical, then delete alias.

    All operations run inside one AGE transaction on ``conn``. Returns
    ``True`` if the merge ran, ``False`` if the alias was already absent
    (already merged or never existed).

    Idempotent: both the ``MERGE`` used to create canonical edges and the
    ``DETACH DELETE`` of an already-missing alias are safe to repeat.

    The caller must ``conn.commit()`` on success or ``conn.rollback()``
    on failure; this function does neither.
    """
    an = str(alias_name).lower().strip()
    at = str(alias_type or "Entity").strip()
    cn = str(canonical_name).lower().strip()
    ct = str(canonical_type or "Entity").strip()

    if not an or not cn:
        return False
    if an == cn and at == ct:
        # Same entity — nothing to merge.
        return False

    if not _canonical_exists(conn, cn, ct):
        logger.warning(
            "[entity_merge] canonical %r (%s) not found — skipping merge of %r",
            cn, ct, an,
        )
        return False

    labels = _fetch_edge_labels(conn, an, at)
    if not labels:
        # Check whether the alias vertex actually exists — _fetch_edge_labels
        # returns [] both when there are no edges AND when the vertex is absent.
        if not _alias_exists(conn, an, at):
            return False  # Already merged or never existed.
        # Orphan vertex with no edges — just update aliases and delete.
        if not _canonical_exists(conn, cn, ct):
            return False
        try:
            _append_alias(conn, an, cn, ct)
            _delete_alias(conn, an, at)
            return True
        except Exception as exc:
            logger.warning(
                "[entity_merge] orphan-alias cleanup failed for %r: %s", an, exc
            )
            raise

    skipped_labels: List[str] = []
    for label in labels:
        try:
            safe = _sanitize_relation_label(label)
        except ValueError as exc:
            logger.warning(
                "[entity_merge] skipping unsafe label %r during merge: %s", label, exc
            )
            skipped_labels.append(label)
            continue
        try:
            _repoint_outbound(conn, safe, an, at, cn, ct)
            _repoint_inbound(conn, safe, an, at, cn, ct)
        except Exception as exc:
            logger.warning(
                "[entity_merge] re-pointing label %s failed during merge %r→%r: %s",
                safe, an, cn, exc,
            )
            raise

    if skipped_labels:
        logger.warning(
            "[entity_merge] refusing to delete alias %r: %d unrepointed labels %r",
            an, len(skipped_labels), skipped_labels,
        )
        raise RuntimeError(
            f"refusing to delete alias {an!r}: unrepointed labels remain {skipped_labels!r}"
        )

    if not _canonical_exists(conn, cn, ct):
        return False
    _append_alias(conn, an, cn, ct)
    _delete_alias(conn, an, at)
    return True
