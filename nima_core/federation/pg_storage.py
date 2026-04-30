"""PostgreSQL hub storage for nima-core federation hub."""
import base64
import logging
import os
import struct
import threading

import psycopg2
import psycopg2.pool

logger = logging.getLogger(__name__)

_POOL: psycopg2.pool.ThreadedConnectionPool | None = None
_POOL_LOCK = threading.Lock()

_POOL_MINCONN = int(os.environ.get("NIMA_PG_POOL_MIN", "2"))
_POOL_MAXCONN = int(os.environ.get("NIMA_PG_POOL_MAX", "10"))


def pg_connect_kwargs() -> dict:
    """Return psycopg2 connection kwargs from environment variables.

    Single source of truth for connection parameters - used by both the
    pool and the dedicated listener connection in pg_listener.py.
    """
    return dict(
        host=os.environ.get("NIMA_PG_HOST", "localhost"),
        port=int(os.environ.get("NIMA_PG_PORT", "5433")),
        database=os.environ.get("NIMA_PG_DATABASE", "nima"),
        user=os.environ.get("NIMA_PG_USER", "nima"),
        password=os.environ.get("NIMA_PG_PASSWORD", ""),
    )


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _POOL
    with _POOL_LOCK:
        if _POOL is not None and not _POOL.closed:
            return _POOL
        _POOL = psycopg2.pool.ThreadedConnectionPool(
            minconn=_POOL_MINCONN,
            maxconn=_POOL_MAXCONN,
            **pg_connect_kwargs(),
        )
        return _POOL


class _PGConn:
    """Context manager that borrows a connection from the pool and returns it."""

    def __enter__(self):
        self._pool = _get_pool()
        self._conn = self._pool.getconn()
        return self._conn

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is not None:
                self._conn.rollback()
            else:
                # Close any implicit open transaction (e.g. from read-only queries)
                # so the connection is not returned to the pool as "idle in transaction".
                self._conn.rollback()
        except Exception:
            pass
        self._pool.putconn(self._conn)


def _binary_to_pg_vector(b: bytes) -> str:
    if len(b) % 4 != 0:
        raise ValueError(f"embedding bytes length {len(b)} is not a multiple of 4")
    n = len(b) // 4
    vec = struct.unpack(f"<{n}f", b)
    return "[" + ",".join(str(v) for v in vec) + "]"


def _pg_vector_to_bytes(v) -> bytes | None:
    """Convert psycopg2 pgvector return value (string or list) to raw float32 bytes."""
    if v is None:
        return None
    try:
        if isinstance(v, str):
            floats = [float(x) for x in v.strip("[]").split(",")]
        elif isinstance(v, (list, tuple)):
            floats = [float(x) for x in v]
        else:
            return None
        return struct.pack(f"<{len(floats)}f", *floats)
    except Exception as exc:
        logger.warning("[pg_storage] pgvector->bytes conversion failed: %s", exc)
        return None


def _clean(s) -> str | None:
    if s is None:
        return None
    return str(s).replace("\x00", "")


def ingest_memory(namespace, text, embedding_b64, created_at, origin_node, origin_local_id, user_id="", layer=None):
    """Insert or update a memory node in PostgreSQL. Returns hub_memory_id.

    On conflict (same origin_node + origin_local_id), updates text, embedding,
    who, layer, and namespace so leaf-side edits propagate to the hub.

    ``layer`` is optional for backward-compat with leaves running older
    client code that doesn't yet send it.
    """
    emb_vec = None
    if embedding_b64:
        try:
            emb_vec = _binary_to_pg_vector(base64.b64decode(embedding_b64))
        except Exception as exc:
            logger.warning("[pg_storage] embedding_b64 decode failed: %s", exc)

    clean_ns = _clean(namespace)
    clean_text = _clean(text)
    clean_on = _clean(origin_node)
    clean_who = _clean(user_id) if user_id else clean_on
    clean_layer = _clean(layer)

    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO memory_nodes "
                "(namespace, text, embedding, created_at, origin_node, "
                " origin_local_id, who, layer, federation_sync_status) "
                "VALUES (%s, %s, %s::vector, %s, %s, %s, %s, %s, 'synced') "
                "ON CONFLICT (origin_node, origin_local_id) "
                "WHERE origin_node IS NOT NULL AND origin_local_id IS NOT NULL "
                "DO UPDATE SET "
                "  text = EXCLUDED.text, "
                "  embedding = COALESCE(EXCLUDED.embedding, memory_nodes.embedding), "
                "  who = EXCLUDED.who, "
                "  layer = COALESCE(EXCLUDED.layer, memory_nodes.layer), "
                "  namespace = EXCLUDED.namespace "
                "RETURNING id",
                (clean_ns, clean_text, emb_vec, created_at,
                 clean_on, origin_local_id, clean_who, clean_layer),
            )
            conn.commit()
            row = cur.fetchone()
            if not row:
                raise RuntimeError(
                    f"ingest_memory upsert returned no row for {clean_on}/{origin_local_id}"
                )
            return row[0]
        except Exception:
            raise
        finally:
            cur.close()


def retrieve_memories_pg(query, namespaces, top_k=10, query_vec=None):
    """Vector similarity search using pgvector cosine distance.

    *query_vec* may be a pre-computed float list (e.g. from the requesting
    leaf node).  When provided, the hub Ollama round-trip is skipped entirely.
    Returns list of (id, text, origin_node, score) tuples.
    """
    if query_vec is None:
        import requests as _requests
        ollama_url = os.environ.get("NIMA_OLLAMA_BASE_URL", "http://localhost:11434")
        try:
            resp = _requests.post(
                f"{ollama_url}/api/embeddings",
                json={"model": os.environ.get("NIMA_OLLAMA_MODEL", "nomic-embed-text:latest"), "prompt": query},
                timeout=30,
            )
            resp.raise_for_status()
            query_vec = resp.json().get("embedding", [])
            if not query_vec:
                return []
        except Exception as exc:
            logger.warning("[pg_storage] embedding failed: %s", exc)
            return []

    query_pg = "[" + ",".join(str(v) for v in query_vec) + "]"
    ns_list = list(namespaces)
    placeholders = ",".join("%s" for _ in ns_list)

    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"SELECT id, text, origin_node, (embedding <=> %s::vector) AS dist "
                f"FROM memory_nodes "
                f"WHERE namespace IN ({placeholders}) AND embedding IS NOT NULL AND is_ghost=0 "
                f"ORDER BY embedding <=> %s::vector "
                f"LIMIT %s",
                (query_pg, *ns_list, query_pg, top_k),
            )
            rows = cur.fetchall()
            return [(r[0], r[1], r[2], max(0.0, 1.0 - r[3])) for r in rows]
        except Exception as exc:
            logger.warning("[pg_storage] vector search failed: %s", exc)
            return []
        finally:
            cur.close()


def get_recent_memories_pg(namespaces, top_k):
    """Get recent memories from PG. Returns (id, text, origin_node) tuples."""
    ns_list = list(namespaces)
    placeholders = ",".join("%s" for _ in ns_list)
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"SELECT id, text, origin_node FROM memory_nodes "
                f"WHERE namespace IN ({placeholders}) AND is_ghost=0 "
                f"ORDER BY id DESC LIMIT %s",
                (*ns_list, top_k),
            )
            return [(r[0], r[1], r[2]) for r in cur.fetchall()]
        finally:
            cur.close()


def pull_memories_pg(cursor, namespaces, origin_node, limit):
    """Pull memories for a leaf (namespace filtering + cursor-based)."""
    ns_list = list(namespaces)
    placeholders = ",".join("%s" for _ in ns_list)
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"SELECT id, namespace, text, origin_node, created_at, who, layer "
                f"FROM memory_nodes "
                f"WHERE id > %s "
                f"  AND namespace IN ({placeholders}) "
                f"  AND is_ghost = 0 "
                f"  AND (origin_node IS NULL OR origin_node != %s) "
                f"ORDER BY id ASC LIMIT %s",
                (cursor, *ns_list, origin_node, limit),
            )
            return [(r[0], r[1], r[2], r[3], r[4], r[5], r[6]) for r in cur.fetchall()]
        finally:
            cur.close()


def hydrate_memories_pg(ids, namespaces):
    """Fetch memory rows by IDs for hydration."""
    if not ids:
        return []
    ns_list = list(namespaces)
    id_placeholders = ",".join("%s" for _ in ids)
    ns_placeholders = ",".join("%s" for _ in ns_list)
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"SELECT id, text, origin_node, embedding "
                f"FROM memory_nodes "
                f"WHERE id IN ({id_placeholders}) "
                f"AND namespace IN ({ns_placeholders}) "
                f"AND is_ghost=0",
                (*ids, *ns_list),
            )
            return [(r[0], r[1], r[2], _pg_vector_to_bytes(r[3])) for r in cur.fetchall()]
        finally:
            cur.close()


def forget_memory_pg(hub_memory_id, origin_node):
    """Delete a hub memory. Returns True if deleted."""
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "DELETE FROM memory_nodes WHERE id=%s AND origin_node=%s",
                (hub_memory_id, origin_node),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            cur.close()


def revoke_node_pg(node_id, now_ms):
    """Revoke a leaf node in PostgreSQL."""
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "UPDATE admission_keys SET status='revoked', revoked_at=%s WHERE node_id=%s",
                (now_ms, node_id),
            )
            conn.commit()
        finally:
            cur.close()


def load_admission_keys_pg():
    """Load all admission keys from PG. Returns list of (node_id, status) tuples."""
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute("SELECT node_id, status FROM admission_keys")
            return [(r[0], r[1]) for r in cur.fetchall()]
        finally:
            cur.close()


def upsert_admission_key_pg(node_id, ed25519_public_key, now_ms):
    """Insert or update an admission key in PostgreSQL."""
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO admission_keys (node_id, ed25519_public_key, status, admitted_at) "
                "VALUES (%s, %s, 'active', %s) "
                "ON CONFLICT(node_id) DO UPDATE SET "
                "ed25519_public_key=excluded.ed25519_public_key, "
                "status='active', admitted_at=excluded.admitted_at",
                (node_id, ed25519_public_key, now_ms),
            )
            conn.commit()
        finally:
            cur.close()


def get_user_groups_pg(user_id: str) -> list:
    """Get group namespaces for a user. Returns list of namespace strings."""
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "SELECT group_namespace FROM user_groups WHERE user_id=%s",
                (user_id,),
            )
            return [r[0] for r in cur.fetchall()]
        except Exception as exc:
            logger.warning("[pg_storage] get_user_groups_pg failed: %s", exc)
            return []
        finally:
            cur.close()


def get_narrative_memories_pg(namespaces, since_ts, limit=500):
    """Get time-windowed memories for narrative synthesis.
    Returns list of (id, text, created_at, origin_node) tuples.
    """
    ns_list = list(namespaces)
    placeholders = ",".join("%s" for _ in ns_list)
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"SELECT id, text, created_at, origin_node FROM memory_nodes "
                f"WHERE namespace IN ({placeholders}) AND is_ghost=0 AND created_at >= %s "
                f"ORDER BY created_at DESC LIMIT %s",
                (*ns_list, since_ts, limit),
            )
            return [(r[0], r[1], r[2], r[3]) for r in cur.fetchall()]
        finally:
            cur.close()


def get_narrative_memories_by_ids_pg(ids, namespaces, since_ts) -> dict:
    """Hydrate narrative memories by ranked IDs with time filter.
    Returns dict of id -> (id, text, created_at, origin_node).
    """
    if not ids:
        return {}
    ns_list = list(namespaces)
    id_placeholders = ",".join("%s" for _ in ids)
    ns_placeholders = ",".join("%s" for _ in ns_list)
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                f"SELECT id, text, created_at, origin_node FROM memory_nodes "
                f"WHERE id IN ({id_placeholders}) "
                f"AND namespace IN ({ns_placeholders}) "
                f"AND is_ghost=0 AND created_at >= %s",
                (*ids, *ns_list, since_ts),
            )
            return {r[0]: r for r in cur.fetchall()}
        finally:
            cur.close()


def hub_rows_by_origin_pg() -> dict:
    """Count non-ghost rows grouped by origin_node. Used by /metrics."""
    with _PGConn() as conn:
        cur = conn.cursor()
        try:
            cur.execute(
                "SELECT COALESCE(origin_node, '<local>') AS leaf, COUNT(*) "
                "FROM memory_nodes WHERE is_ghost=0 GROUP BY leaf"
            )
            return {str(r[0]): int(r[1]) for r in cur.fetchall()}
        finally:
            cur.close()
