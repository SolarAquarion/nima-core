"""Apache AGE knowledge graph operations for the federation hub.

Every AGE operation requires:
  1. ``LOAD 'age'`` on the connection.
  2. ``SET search_path = ag_catalog, "$user", public``.

Because :class:`_PGConn` borrows connections from a pool, the extension and
search_path must be re-primed on every borrow — they are connection-local
state. The :func:`_age_cursor` and :func:`_age_conn` context managers bake
this discipline in so callers never have to think about it.

AGE ``cypher()`` value parameters are passed as a JSON object (``%s`` bound
to ``json.dumps(params)``). Edge/vertex labels cannot be parameterized, so
dynamic labels (e.g. relation types like KNOWS, WORKS_ON) are interpolated
into the f-string after strict ``[A-Z0-9_]`` sanitization.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import threading
from typing import Iterable, List, Tuple

from nima_core.federation.pg_storage import _PGConn

logger = logging.getLogger(__name__)

# Graph name is interpolated into cypher() calls as SQL text (AGE does not
# accept a parameterized graph name), so we must validate it at load time
# to prevent injection via the NIMA_HUB_GRAPH_NAME env var.
_GRAPH_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")

# Thread-safe counter for unique PREPARE statement names within a connection.
_prepare_counter = 0
_prepare_counter_lock = threading.Lock()


def _cypher_execute(cur, query: str, params_json: str) -> list:
    """Execute a cypher() call via PREPARE/EXECUTE for server-side binding.

    psycopg2's ``%s`` performs client-side string substitution, but Apache AGE
    requires the third argument of ``cypher()`` to be a **server-side parameter**
    (``$1``).  This helper wraps the query in ``PREPARE`` / ``EXECUTE`` so the
    JSON payload reaches AGE as a proper server parameter.
    """
    global _prepare_counter
    with _prepare_counter_lock:
        _prepare_counter += 1
        n = _prepare_counter
    stmt = f"_nima_cypher_{n}"
    cur.execute(f"PREPARE {stmt}(ag_catalog.agtype) AS {query}")
    try:
        cur.execute(f"EXECUTE {stmt}(%s)", (params_json,))
        result = cur.fetchall()
    finally:
        try:
            cur.execute(f"DEALLOCATE {stmt}")
        except Exception:
            logger.debug("[pg_graph] DEALLOCATE %s failed", stmt, exc_info=True)
    return result


def _validate_graph_name(name: str) -> str:
    """Validate AGE graph name is a safe SQL identifier."""
    if not _GRAPH_NAME_RE.match(name):
        raise ValueError(
            f"NIMA_HUB_GRAPH_NAME {name!r} is not a valid identifier. "
            "Use only letters, digits, and underscores, starting with a letter or underscore."
        )
    return name


NIMA_HUB_GRAPH_NAME: str = _validate_graph_name(
    os.environ.get("NIMA_HUB_GRAPH_NAME", "nima_kg")
)

# Only uppercase letters, digits, and underscores allowed in relation labels.
# AGE requires labels to start with a letter; we also enforce max length.
_RELATION_LABEL_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


def _sanitize_relation_label(label: str) -> str:
    """Return a safe AGE-compatible relation label, or raise ValueError."""
    up = str(label or "").strip().upper().replace(" ", "_")
    # Drop any character that isn't an uppercase letter, digit, or underscore.
    up = re.sub(r"[^A-Z0-9_]", "", up)
    if not up:
        raise ValueError(f"empty relation label after sanitization: {label!r}")
    if not up[0].isalpha():
        up = "R_" + up
    up = up[:64]
    if not _RELATION_LABEL_RE.match(up):
        raise ValueError(f"invalid relation label after sanitization: {up!r}")
    return up


def _prime_age_conn(conn) -> None:
    """Load AGE and set search_path on *conn*.

    Must run on every borrow from the pool: _PGConn.__exit__ always calls
    rollback(), which reverts the transaction-scoped SET search_path, so
    caching the primed state across pool borrows causes intermittent AGE
    failures on connection reuse.
    """
    cur = conn.cursor()
    try:
        cur.execute("LOAD 'age'")
        cur.execute('SET search_path = ag_catalog, "$user", public')
    finally:
        cur.close()


@contextlib.contextmanager
def _age_cursor(conn):
    """Yield a cursor on *conn* with AGE loaded and search_path set.

    Caller remains responsible for ``conn.commit()`` / ``conn.rollback()``.
    """
    _prime_age_conn(conn)
    cur = conn.cursor()
    try:
        yield cur
    finally:
        cur.close()


@contextlib.contextmanager
def _age_conn():
    """Borrow a pooled connection and prime it for AGE.

    Yields the raw connection. Caller controls commit/rollback so multiple
    graph writes for one memory land atomically.
    """
    with _PGConn() as conn:
        _prime_age_conn(conn)
        yield conn


def ensure_graph_exists() -> None:
    """Create the AGE graph if it doesn't already exist. Idempotent."""
    with _age_conn() as conn:
        with _age_cursor(conn) as cur:
            try:
                cur.execute(
                    "SELECT 1 FROM ag_catalog.ag_graph WHERE name = %s",
                    (NIMA_HUB_GRAPH_NAME,),
                )
                row = cur.fetchone()
                if row is None:
                    cur.execute(f"SELECT create_graph('{NIMA_HUB_GRAPH_NAME}')")
                    conn.commit()
                    logger.info("[pg_graph] created AGE graph %r", NIMA_HUB_GRAPH_NAME)
                else:
                    logger.debug("[pg_graph] AGE graph %r already exists", NIMA_HUB_GRAPH_NAME)
            except Exception as exc:
                conn.rollback()
                logger.error("[pg_graph] ensure_graph_exists failed: %s", exc)
                raise


# ── Vertex upserts ────────────────────────────────────────────────────────────


def upsert_memory_vertex(conn, hub_id: int, namespace: str, origin_node) -> None:
    """MERGE a Memory vertex keyed by hub_id."""
    params = {
        "hub_id": int(hub_id),
        "namespace": str(namespace or ""),
        "origin_node": str(origin_node) if origin_node else "",
    }
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MERGE (m:Memory {{hub_id: $hub_id}})
            SET m.namespace = $namespace, m.origin_node = $origin_node
            RETURN m
        $$, $1) AS (result agtype)
    """
    with _age_cursor(conn) as cur:
        _cypher_execute(cur, query, json.dumps(params))


def upsert_hub_node_vertex(conn, node_id: str) -> None:
    """MERGE a HubNode vertex keyed by node_id."""
    if not node_id:
        return
    params = {"node_id": str(node_id)}
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MERGE (n:HubNode {{node_id: $node_id}})
            RETURN n
        $$, $1) AS (result agtype)
    """
    with _age_cursor(conn) as cur:
        _cypher_execute(cur, query, json.dumps(params))


def upsert_entity_vertex(
    conn, name: str, entity_type: str, namespace: str = ""
) -> None:
    """MERGE an Entity vertex keyed by (name, entity_type).

    The AGE write is authoritative. Inventory mirroring is the caller's
    responsibility and must happen AFTER the AGE transaction commits so
    inventory rows are never orphaned by a subsequent rollback.
    """
    if not name:
        return
    norm_name = str(name).lower().strip()
    norm_type = str(entity_type or "").strip() or "Entity"
    params = {
        "name": norm_name,
        "entity_type": norm_type,
    }
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MERGE (e:Entity {{name: $name, entity_type: $entity_type}})
            RETURN e
        $$, $1) AS (result agtype)
    """
    with _age_cursor(conn) as cur:
        _cypher_execute(cur, query, json.dumps(params))


# ── Edge upserts ──────────────────────────────────────────────────────────────


def link_memory_to_entity(
    conn, hub_id: int, entity_name: str, entity_type: str, confidence: float = 1.0
) -> None:
    """MERGE a MENTIONS edge from Memory(hub_id) to Entity(name, type)."""
    if not entity_name:
        return
    params = {
        "hub_id": int(hub_id),
        "name": str(entity_name).lower().strip(),
        "entity_type": str(entity_type or "Entity").strip(),
        "confidence": float(confidence),
    }
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (m:Memory {{hub_id: $hub_id}})
            MATCH (e:Entity {{name: $name, entity_type: $entity_type}})
            MERGE (m)-[r:MENTIONS]->(e)
            SET r.confidence = $confidence
            RETURN r
        $$, $1) AS (result agtype)
    """
    with _age_cursor(conn) as cur:
        _cypher_execute(cur, query, json.dumps(params))


def link_memory_to_hub_node(conn, hub_id: int, node_id: str) -> None:
    """MERGE an AUTHORED_BY edge from Memory(hub_id) to HubNode(node_id)."""
    if not node_id:
        return
    params = {"hub_id": int(hub_id), "node_id": str(node_id)}
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (m:Memory {{hub_id: $hub_id}})
            MATCH (n:HubNode {{node_id: $node_id}})
            MERGE (m)-[r:AUTHORED_BY]->(n)
            RETURN r
        $$, $1) AS (result agtype)
    """
    with _age_cursor(conn) as cur:
        _cypher_execute(cur, query, json.dumps(params))


def upsert_relation_edge(
    conn,
    source: str,
    source_type: str,
    target: str,
    target_type: str,
    relation: str,
    fact: str = "",
) -> None:
    """MERGE a dynamic-labeled relation edge between two Entity vertices.

    The relation label is interpolated into the f-string after strict
    sanitization (``[A-Z0-9_]`` only) because AGE does not support
    parameterized edge labels.
    """
    if not source or not target:
        return
    label = _sanitize_relation_label(relation)
    params = {
        "source": str(source).lower().strip(),
        "source_type": str(source_type or "Entity").strip(),
        "target": str(target).lower().strip(),
        "target_type": str(target_type or "Entity").strip(),
        "fact": str(fact or ""),
    }
    # Ensure both endpoints exist before linking.
    upsert_entity_vertex(conn, params["source"], params["source_type"])
    upsert_entity_vertex(conn, params["target"], params["target_type"])
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (s:Entity {{name: $source, entity_type: $source_type}})
            MATCH (t:Entity {{name: $target, entity_type: $target_type}})
            MERGE (s)-[r:{label}]->(t)
            SET r.fact = $fact
            RETURN r
        $$, $1) AS (result agtype)
    """
    with _age_cursor(conn) as cur:
        _cypher_execute(cur, query, json.dumps(params))


# ── Query helpers ─────────────────────────────────────────────────────────────


def _agtype_to_python(value):
    """Strip AGE type annotations and coerce to Python scalar/dict.

    AGE returns values as strings like ``"foo"::text`` or ``42::int`` or
    ``{"k": "v"}::vertex``. We only need the raw value part; a best-effort
    JSON parse covers both scalar strings (quoted) and object payloads.
    """
    if value is None:
        return None
    raw = str(value)
    # Drop the "::type" suffix if present.
    if "::" in raw:
        raw = raw.rsplit("::", 1)[0]
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, ValueError):
        return raw.strip('"')


def get_entity_mentions(
    namespaces: Iterable[str], limit: int = 50
) -> List[Tuple[str, str, int]]:
    """Return top entities mentioned in memories within *namespaces*.

    Returns a list of (entity_name, entity_type, mention_count) tuples,
    sorted by count descending.
    """
    ns_list = [str(ns) for ns in namespaces if ns]
    if not ns_list:
        return []
    params = {"namespaces": ns_list, "limit": int(limit)}
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (m:Memory)-[:MENTIONS]->(e:Entity)
            WHERE m.namespace IN $namespaces
            RETURN e.name, e.entity_type, count(m) AS mentions
            ORDER BY mentions DESC
            LIMIT $limit
        $$, $1) AS (name agtype, entity_type agtype, mentions agtype)
    """
    results: List[Tuple[str, str, int]] = []
    with _age_conn() as conn:
        with _age_cursor(conn) as cur:
            try:
                for row in _cypher_execute(cur, query, json.dumps(params)):
                    name = _agtype_to_python(row[0])
                    etype = _agtype_to_python(row[1])
                    count = _agtype_to_python(row[2])
                    try:
                        count_int = int(count)
                    except (TypeError, ValueError):
                        count_int = 0
                    results.append((str(name or ""), str(etype or ""), count_int))
            except Exception as exc:
                conn.rollback()
                logger.warning("[pg_graph] get_entity_mentions failed: %s", exc)
                return []
    return results


def get_entity_neighbors(
    entity_name: str, namespaces: Iterable[str], limit: int = 20
) -> List[Tuple[str, str, str]]:
    """Return entities related to *entity_name* via any edge.

    Returns a list of (neighbor_name, neighbor_type, relation_type) tuples.
    Namespace filter restricts the search to entities reachable from
    memories in the caller's namespaces.
    """
    if not entity_name:
        return []
    ns_list = [str(ns) for ns in namespaces if ns]
    if not ns_list:
        return []
    params = {
        "entity_name": str(entity_name).lower().strip(),
        "namespaces": ns_list,
        "limit": int(limit),
    }
    # Both hops are namespace-gated: the neighbor must be reachable from a
    # memory in the caller's namespaces to prevent cross-namespace entity leaks.
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (m:Memory)-[:MENTIONS]->(src:Entity {{name: $entity_name}})
            WHERE m.namespace IN $namespaces
            MATCH (src)-[r]-(neighbor:Entity)
            WHERE EXISTS {{
                MATCH (m2:Memory)-[:MENTIONS]->(neighbor)
                WHERE m2.namespace IN $namespaces
            }}
            RETURN DISTINCT neighbor.name, neighbor.entity_type, type(r)
            LIMIT $limit
        $$, $1) AS (name agtype, entity_type agtype, rel agtype)
    """
    results: List[Tuple[str, str, str]] = []
    with _age_conn() as conn:
        with _age_cursor(conn) as cur:
            try:
                for row in _cypher_execute(cur, query, json.dumps(params)):
                    name = _agtype_to_python(row[0])
                    etype = _agtype_to_python(row[1])
                    rel = _agtype_to_python(row[2])
                    results.append((str(name or ""), str(etype or ""), str(rel or "")))
            except Exception as exc:
                conn.rollback()
                logger.warning("[pg_graph] get_entity_neighbors failed: %s", exc)
                return []
    return results


def get_memories_by_entity_pg(
    entity_names: Iterable[str], namespaces: Iterable[str], limit: int = 20
) -> List[int]:
    """Return hub memory ids whose Memory vertex MENTIONS any of *entity_names*.

    Used by ``hub_rrf._entity_signal`` to turn a set of query-token
    entity candidates into a ranked list of candidate memories. Entity
    names are lowercased to match how ``upsert_entity_vertex`` stores
    them.
    """
    name_list = [str(n).lower().strip() for n in entity_names if n]
    ns_list = [str(ns) for ns in namespaces if ns]
    if not name_list or not ns_list:
        return []
    params = {
        "entity_names": name_list,
        "namespaces": ns_list,
        "limit": int(limit),
    }
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (m:Memory)-[:MENTIONS]->(e:Entity)
            WHERE e.name IN $entity_names AND m.namespace IN $namespaces
            RETURN m.hub_id
            ORDER BY m.hub_id DESC
            LIMIT $limit
        $$, $1) AS (hub_id agtype)
    """
    results: List[int] = []
    seen: set = set()
    with _age_conn() as conn:
        with _age_cursor(conn) as cur:
            try:
                for row in _cypher_execute(cur, query, json.dumps(params)):
                    hub_id = _agtype_to_python(row[0])
                    try:
                        hub_int = int(hub_id)
                    except (TypeError, ValueError):
                        continue
                    if hub_int in seen:
                        continue
                    seen.add(hub_int)
                    results.append(hub_int)
            except Exception as exc:
                conn.rollback()
                logger.warning("[pg_graph] get_memories_by_entity_pg failed: %s", exc)
                return []
    return results


def get_cross_device_entities(limit: int = 20) -> List[Tuple[str, str, int, List[str]]]:
    """Return entities mentioned by 2+ different origin_nodes.

    Returns (entity_name, entity_type, node_count, nodes_list) tuples.
    Admin-only; not namespace-filtered.
    """
    params = {"limit": int(limit)}
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (m:Memory)-[:MENTIONS]->(e:Entity)
            WHERE m.origin_node IS NOT NULL AND m.origin_node <> ''
            WITH e, collect(DISTINCT m.origin_node) AS nodes
            WHERE size(nodes) >= 2
            RETURN e.name, e.entity_type, size(nodes) AS node_count, nodes
            ORDER BY node_count DESC
            LIMIT $limit
        $$, $1) AS (name agtype, entity_type agtype, node_count agtype, nodes agtype)
    """
    results: List[Tuple[str, str, int, List[str]]] = []
    with _age_conn() as conn:
        with _age_cursor(conn) as cur:
            try:
                for row in _cypher_execute(cur, query, json.dumps(params)):
                    name = _agtype_to_python(row[0])
                    etype = _agtype_to_python(row[1])
                    count = _agtype_to_python(row[2])
                    nodes = _agtype_to_python(row[3])
                    try:
                        count_int = int(count)
                    except (TypeError, ValueError):
                        count_int = 0
                    if isinstance(nodes, list):
                        nodes_list = [str(n) for n in nodes]
                    else:
                        nodes_list = []
                    results.append((str(name or ""), str(etype or ""), count_int, nodes_list))
            except Exception as exc:
                conn.rollback()
                logger.warning("[pg_graph] get_cross_device_entities failed: %s", exc)
                return []
    return results


# ── Entity resolution helpers ────────────────────────────────────────────────


def upsert_entity_inventory(name: str, entity_type: str, namespace: str) -> None:
    """Mirror an entity into the plain-PG ``entity_inventory`` table.

    Called from :func:`upsert_entity_vertex` after the AGE MERGE so the
    hub entity resolver can run trigram similarity + blocking queries in
    plain PostgreSQL (AGE lacks pg_trgm support inside Cypher).

    Best-effort: logs and swallows exceptions so inventory failures never
    abort the caller's AGE transaction. Uses its own ``_PGConn`` borrow so
    it does not share a transaction with the graph write.
    """
    from nima_core.federation.pg_storage import _PGConn

    norm_name = str(name).lower().strip()
    norm_type = str(entity_type or "").strip() or "Entity"
    norm_ns = str(namespace or "").strip()
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            if norm_ns:
                cur.execute(
                    "INSERT INTO entity_inventory (name, entity_type, namespaces, mention_count) "
                    "VALUES (%s, %s, ARRAY[%s], 1) "
                    "ON CONFLICT (name, entity_type) DO UPDATE SET "
                    "namespaces = array(SELECT DISTINCT unnest(entity_inventory.namespaces || ARRAY[EXCLUDED.namespaces[1]])), "
                    "mention_count = entity_inventory.mention_count + 1",
                    (norm_name, norm_type, norm_ns),
                )
            else:
                cur.execute(
                    "INSERT INTO entity_inventory (name, entity_type, mention_count) "
                    "VALUES (%s, %s, 1) "
                    "ON CONFLICT (name, entity_type) DO UPDATE SET "
                    "mention_count = entity_inventory.mention_count + 1",
                    (norm_name, norm_type),
                )
            conn.commit()
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.warning("[pg_graph] upsert_entity_inventory failed: %s", exc)
        finally:
            cur.close()


def get_entity_shared_memories(
    name_a: str, type_a: str, name_b: str, type_b: str
) -> Tuple[int, int, int]:
    """Return ``(shared_memories, count_a, count_b)`` for two entities.

    Used by the hub entity resolver's graph-proximity scorer. ``shared`` is
    the number of Memory vertices that MENTION both entities;  ``count_a``
    / ``count_b`` are each entity's total Memory-mention count. The caller
    forms a Jaccard-style ratio from these (shared / min(a, b)).

    Returns ``(0, 0, 0)`` on any error so scoring degrades gracefully.
    """
    if not name_a or not name_b:
        return (0, 0, 0)
    params = {
        "name_a": str(name_a).lower().strip(),
        "type_a": str(type_a or "").strip() or "Entity",
        "name_b": str(name_b).lower().strip(),
        "type_b": str(type_b or "").strip() or "Entity",
    }
    query = f"""
        SELECT * FROM cypher('{NIMA_HUB_GRAPH_NAME}', $$
            MATCH (ea:Entity {{name: $name_a, entity_type: $type_a}}),
                  (eb:Entity {{name: $name_b, entity_type: $type_b}})
            OPTIONAL MATCH (ea)<-[:MENTIONS]-(ma:Memory)
            WITH ea, eb, count(DISTINCT ma) AS count_a
            OPTIONAL MATCH (eb)<-[:MENTIONS]-(mb:Memory)
            WITH ea, eb, count_a, count(DISTINCT mb) AS count_b
            OPTIONAL MATCH (ea)<-[:MENTIONS]-(m:Memory)-[:MENTIONS]->(eb)
            RETURN count_a, count_b, count(DISTINCT m) AS shared
        $$, $1) AS (count_a agtype, count_b agtype, shared agtype)
    """
    try:
        with _age_conn() as conn:
            with _age_cursor(conn) as cur:
                try:
                    _cypher_rows = _cypher_execute(cur, query, json.dumps(params))
                    row = _cypher_rows[0] if _cypher_rows else None
                except Exception as exc:
                    conn.rollback()
                    logger.warning(
                        "[pg_graph] get_entity_shared_memories failed: %s", exc
                    )
                    return (0, 0, 0)
    except Exception as exc:
        logger.warning("[pg_graph] get_entity_shared_memories conn failed: %s", exc)
        return (0, 0, 0)
    if not row:
        return (0, 0, 0)
    try:
        count_a = int(_agtype_to_python(row[0]) or 0)
        count_b = int(_agtype_to_python(row[1]) or 0)
        shared = int(_agtype_to_python(row[2]) or 0)
    except (TypeError, ValueError):
        return (0, 0, 0)
    return (shared, count_a, count_b)
