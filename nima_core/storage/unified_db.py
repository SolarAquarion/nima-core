"""Unified SQLite database for NIMA 2.0 — single file, all extensions."""

from __future__ import annotations

import struct
import threading
import time
from pathlib import Path
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

# Serializes ``sqlite_vec.load(conn)`` across threads. Extension
# loading mutates shared SQLite extension-registry state; if two
# threads call ``load_extension`` concurrently while a third is
# in the middle of an FTS5 query on another connection, we observe
# a bus error in the FTS5 cursor. Holding this lock during extension
# load eliminates the race without touching the query hot path.
_EXTENSION_LOAD_LOCK = threading.Lock()

import logging  # noqa: E402
import sqlite3 as _stdlib_sqlite3  # noqa: E402

# Per-path "schema already initialized" cache.
#
# Prior behavior ran every migration and `_create_schema` on EVERY
# connection open. Under parallel retrieval (6 signals opening their
# own connections concurrently) this serialized every worker on
# SQLite's schema lock — turning sub-millisecond queries into multi-
# second hangs. We now run the init work exactly once per DB path
# per process, protected by a lock for first-call safety.
_SCHEMA_INIT_LOCK = threading.Lock()
_SCHEMA_INITIALIZED_PATHS: Set[str] = set()


def reset_schema_init_cache() -> None:
    """Forget which DB paths have been initialized.

    Tests that delete or replace the DB file between connections MUST
    call this; otherwise the next ``get_unified_conn`` will skip
    schema creation on a fresh file and raise ``no such table``.
    """
    with _SCHEMA_INIT_LOCK:
        _SCHEMA_INITIALIZED_PATHS.clear()

logger = logging.getLogger(__name__)

# sqlean is REQUIRED. It used to be optional with a stdlib sqlite3 fallback,
# but the fallback caused subtle production failures: stdlib sqlite3 has
# different locking semantics, lacks the FTS5 tokenizers NIMA depends on,
# and silently degrades retrieval quality. Bots running the fallback path
# were the dominant source of "DB locks on other bots" reports. Failing
# loud at import is the only honest behavior.
try:
    import sqlean
    import sqlean.extensions as _sqlean_ext
except ImportError as _exc:
    raise ImportError(
        "nima_core requires sqlean.py. Install it with:\n"
        "    uv pip install sqlean.py\n"
        "or:\n"
        "    python3 -m pip install sqlean.py\n\n"
        "There is no stdlib-sqlite3 fallback — stdlib sqlite3 lacks the "
        "FTS5 tokenizers and locking semantics NIMA's retrieval pipeline "
        "depends on, and falling back silently is what caused the recurring "
        "'DB locks' reports across the fleet."
    ) from _exc

# Enable sqlean extensions ONCE at import time. Previously
# ``get_unified_conn`` called ``_sqlean_ext.enable_all()`` on every
# connection open, which mutates SQLite's global extension registry.
# When another thread had an active FTS5 query in flight, the registry
# mutation corrupted its cursor state and produced a bus error. Calling
# it once at import ensures the global state is stable by the time any
# query runs.
try:
    _sqlean_ext.enable_all()
except Exception:  # pragma: no cover
    pass

# sqlite_vec is REQUIRED for vector retrieval. Same rationale — a silent
# fallback to "no vector search" produces opaque retrieval-quality
# regressions that are hard to debug.
try:
    import sqlite_vec
except ImportError as _exc:
    raise ImportError(
        "nima_core requires sqlite-vec. Install it with:\n"
        "    uv pip install sqlite-vec\n"
        "or:\n"
        "    python3 -m pip install sqlite-vec\n\n"
        "Vector retrieval is the load-bearing path for /retrieve; there "
        "is no fallback."
    ) from _exc

# Compatibility export: nima_core.cognition.rrf_retriever and other
# modules import _HAS_SQLITE_VEC from here to gate their vec paths.
# Now that the import is required, the value is always True — but the
# symbol must remain so existing importers don't break at import time.
_HAS_SQLITE_VEC = True

from nima_core.config import NIMA_HOME as _CFG_NIMA_HOME, NIMA_DB_PATH as _CFG_DB_PATH  # noqa: E402
from nima_core.storage.db_health import (  # noqa: E402
    apply_safety_pragmas,
    db_path_of,
    install_drift_detector,
    run_integrity_check,
    set_db_health,
    mark_db_corrupt,
    with_writer_lock,
    writer_lock_held_count,
    DBHealthStatus,
)


def _writer(fn):
    """Wrap a module-level write helper so it holds the process-wide
    ``with_writer_lock`` for the duration of its SQL. Reads db_path off
    ``conn`` (stamped by ``get_unified_conn``) for cross-process safety;
    a connection without the attribute still serializes via the
    in-process RLock layer. Reentrant: callers may wrap a multi-helper
    transaction in their own ``with_writer_lock`` block — the decorator
    re-enters cheaply.

    First positional arg must be ``conn``.
    """
    import functools as _ft

    @_ft.wraps(fn)
    def wrapper(conn, *args, **kwargs):
        with with_writer_lock(db_path=db_path_of(conn)):
            result = fn(conn, *args, **kwargs)
            # Commit at the outermost lock level so the SQLite WAL write
            # lock is surrendered before _WRITER_LOCK is released.  When
            # writer_lock_held_count()==1 this is the sole holder; when
            # >1 a caller already holds the lock and owns the transaction
            # boundary — skip the commit so we don't interrupt it.
            if writer_lock_held_count() == 1:
                try:
                    conn.commit()
                except Exception as _commit_exc:
                    _log.warning(
                        "[_writer] commit failed for %s: %s",
                        fn.__name__, _commit_exc,
                    )
            return result
    return wrapper

_log = logging.getLogger(__name__)

_NIMA_HOME = _CFG_NIMA_HOME
_DB_PATH = _CFG_DB_PATH
_ALLOWED_TABLES = frozenset(
    {
        "memory_nodes",
        "memory_edges",
        "memory_turns",
        "memory_fts",
        "bayes_scores",
        "hebbian_edges",
        "embedding_cache",
        "nima_dream_runs",
        "nima_insights",
        "nima_patterns",
        "nima_suppressed_memories",
        "nima_pruner_runs",
        "nima_lucid_moments",
        "profiles",
        "tool_call_memories",
        "memories_vec",
        "dream_vectors",
        "somni_consolidation_runs",
        "dream_memories",
        "entities",
        "edges",
        "entity_versions",
        "memory_entities",
        "knowledge_relations",
        "memory_kernels",
        "ner_extraction_log",
        "entity_processing_log",
        # Affective Core tables
        "memory_affective_tags",
        "entity_affective_profiles",
        "response_patterns",
        # Federation (PR4)
        "admission_keys",
    }
)


def _validate_table_name(table: str) -> str:
    """Validate that *table* is in the ``_ALLOWED_TABLES`` whitelist.

    Call this before any code path that accepts an externally-supplied table
    name to prevent SQL injection.  Currently all schema operations in this
    module use hard-coded table names, but this helper is retained for callers
    (e.g. dynamic query builders) that may accept user/plugin-supplied names.
    """
    if table not in _ALLOWED_TABLES:
        raise ValueError(f"Disallowed table name: {table}")
    return table


def _db_path() -> Path:
    return _DB_PATH


def _migrate_federation_unique_index(conn: Any) -> None:
    """Create unique index on (origin_node, origin_local_id) for idempotent federation ingest.

    Uses CREATE UNIQUE INDEX IF NOT EXISTS so it is safe to call on every connection.
    The partial WHERE clause excludes local rows (origin_node IS NULL) so non-federated
    rows are never affected.

    If an existing DB already contains duplicate (origin_node, origin_local_id)
    pairs the index cannot be created. In that case we emit a loud WARNING so
    the operator knows /federation/ingest is running WITHOUT its idempotency
    guarantee until the duplicates are reconciled.
    """
    try:
        dup_row = conn.execute(
            """
            SELECT origin_node, origin_local_id, COUNT(*) AS c
            FROM memory_nodes
            WHERE origin_node IS NOT NULL AND origin_local_id IS NOT NULL
            GROUP BY origin_node, origin_local_id
            HAVING c > 1
            LIMIT 1
            """
        ).fetchone()
        if dup_row is not None:
            _log.warning(
                "federation unique index NOT created — duplicate "
                "(origin_node=%r, origin_local_id=%r) already exists in "
                "memory_nodes. /federation/ingest will run WITHOUT idempotency "
                "until duplicates are resolved.",
                dup_row[0], dup_row[1],
            )
            return
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_nodes_origin_unique "
            "ON memory_nodes (origin_node, origin_local_id) "
            "WHERE origin_node IS NOT NULL AND origin_local_id IS NOT NULL"
        )
        conn.commit()
    except Exception as exc:  # pragma: no cover
        _log.warning("federation unique index migration failed: %s", exc)


class _StdlibConnWrapper:
    """Forwarding wrapper around a stdlib ``sqlite3.Connection``.

    Stdlib ``sqlite3.Connection`` rejects arbitrary attribute assignment
    (no ``__dict__``) and weak references (not weak-ref-able), so we
    can't stamp ``_nima_db_path`` directly and can't use a
    ``WeakKeyDictionary`` either. Wrapping is the only reliable way to
    thread the path through to ``with_writer_lock`` via ``db_path_of``.

    Forwards every attribute, context manager, and ``close`` semantics
    to the wrapped connection. All SQL methods (``execute``,
    ``executemany``, ``commit``, ``rollback``, ``cursor``, iteration,
    etc.) go through ``__getattr__`` so callers see the same API surface
    as the raw connection.
    """

    __slots__ = ("_conn", "_nima_db_path")

    def __init__(self, conn: Any) -> None:
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "_nima_db_path", None)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_conn"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("_conn", "_nima_db_path"):
            object.__setattr__(self, name, value)
        else:
            setattr(object.__getattribute__(self, "_conn"), name, value)

    def __enter__(self) -> "_StdlibConnWrapper":
        object.__getattribute__(self, "_conn").__enter__()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
        return object.__getattribute__(self, "_conn").__exit__(exc_type, exc_val, exc_tb)

    def close(self) -> None:
        object.__getattribute__(self, "_conn").close()


class _CheckpointOnCloseConn:
    """Thin wrapper around a sqlean connection that runs
    ``PRAGMA wal_checkpoint(PASSIVE)`` before ``close()``.

    When a sqlean+sqlite_vec connection closes it may checkpoint WAL
    pages written by sqlite_vec's shadow tables. Those pages use
    sqlite_vec's internal format which stdlib ``sqlite3`` cannot
    interpret, causing subsequent ``PRAGMA quick_check`` or plain
    queries via stdlib to raise ``disk I/O error`` or
    ``database disk image is malformed``.

    A passive checkpoint flushes completed WAL frames back into the
    main DB file in standard SQLite page format before the connection
    is handed back to the OS, keeping the file readable by stdlib.
    """

    # _nima_db_path is stored on the wrapper itself (not forwarded to the
    # sqlean connection, which is a C-extension object that rejects
    # arbitrary attributes). Keeping it wrapper-local also means a conn
    # that's been unwrapped via ``._conn`` won't see it — but the codebase
    # always deals with the wrapper so that's fine.
    __slots__ = ("_conn", "_nima_db_path")

    def __init__(self, conn: Any) -> None:
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "_nima_db_path", None)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_conn"), name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("_conn", "_nima_db_path"):
            object.__setattr__(self, name, value)
        else:
            setattr(object.__getattribute__(self, "_conn"), name, value)

    def __enter__(self) -> "_CheckpointOnCloseConn":
        object.__getattribute__(self, "_conn").__enter__()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
        return object.__getattribute__(self, "_conn").__exit__(exc_type, exc_val, exc_tb)

    def close(self) -> None:
        conn = object.__getattribute__(self, "_conn")
        # Disable mmap before checkpointing. sqlean connections set
        # mmap_size=256MB via SAFETY_PRAGMAS; when a checkpoint invalidates
        # mmap-backed WAL pages on macOS, subsequent stdlib sqlite3 reads
        # of those pages can return SQLITE_IOERR (EIO). Resetting mmap_size
        # to 0 ensures the checkpoint writes use pread/pwrite only.
        try:
            conn.execute("PRAGMA mmap_size=0")
        except Exception:
            pass
        # Switch from WAL back to DELETE journal mode. This is the most
        # reliable way to clear the WAL — SQLite checkpoints all frames
        # into the main DB file and removes the WAL and SHM sidecar files
        # as part of the journal_mode transition. After this, stdlib
        # sqlite3 readers will not encounter any sqlite_vec shadow-table
        # WAL frames they cannot interpret.
        #
        # We then immediately switch back to WAL so the next connection
        # that opens the DB finds it in the expected WAL mode. If the
        # DELETE→WAL round-trip fails for any reason (e.g. active readers
        # holding a shared lock that prevents journal mode change), fall
        # back to a TRUNCATE checkpoint which zeroes the WAL file.
        _wal_cleared = False
        try:
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA journal_mode=WAL")
            _wal_cleared = True
        except Exception:
            pass
        if not _wal_cleared:
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
        conn.close()


def get_unified_conn(db_path: str | Path | None = None) -> Any:
    """Return a database connection with NIMA extensions loaded when available.

    Falls back to stdlib ``sqlite3`` when *sqlean* is not installed and skips
    vector-table loading when *sqlite_vec* is absent.

    Schema migrations and `_create_schema` run exactly once per DB path
    per process (see ``_SCHEMA_INITIALIZED_PATHS``). Running DDL on every
    open previously serialized parallel signal retrieval on SQLite's
    schema lock and caused multi-second hangs under concurrent load.
    Tests that recreate the DB file must call
    :func:`reset_schema_init_cache`.
    """
    path = Path(db_path) if db_path else _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path_key = str(path)

    # sqlean is required (enforced at module-import). _sqlean_ext.enable_all()
    # was called ONCE at module-import time (see top of file). Do NOT call it
    # here — it races with in-flight FTS5 queries on other threads.
    connect = getattr(sqlean, "connect")
    conn = _CheckpointOnCloseConn(connect(str(path)))

    # Stamp the db_path so write helpers can pass it to
    # with_writer_lock(db_path=...) via db_health.db_path_of(conn). Both
    # wrapper types accept the assignment via their __slots__.
    conn._nima_db_path = str(path)

    # Safety pragmas MUST run before any query — they affect durability,
    # locking, and mmap behavior that later queries depend on. See
    # nima_core.storage.db_health.SAFETY_PRAGMAS for the policy.
    apply_safety_pragmas(conn)

    # Drift detector: when NIMA_WRITE_LOCK_STRICT=1, logs a WARNING the
    # first time a write runs outside with_writer_lock. Zero overhead
    # when the env var is unset.
    install_drift_detector(conn)

    # sqlite_vec is required (enforced at module-import).
    with _EXTENSION_LOAD_LOCK:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)

    if path_key not in _SCHEMA_INITIALIZED_PATHS:
        with _SCHEMA_INIT_LOCK:
            if path_key not in _SCHEMA_INITIALIZED_PATHS:
                # Integrity gate: run BEFORE migrations so a corrupt DB
                # is flagged even if DDL against it would have raised.
                ok, details = run_integrity_check(conn)
                if ok:
                    set_db_health(
                        path_key,
                        DBHealthStatus.OK,
                        reason="first-open quick_check",
                    )
                    # Migrations only make sense on a readable DB.
                    _migrate_memory_node_columns(conn)
                    _migrate_edges_columns(conn)
                    _create_schema(conn)
                    _migrate_federation_unique_index(conn)
                    _warn_if_nima_migrations_pending(path_key, conn=conn)
                    _try_merge_graph_db(path_key)
                else:
                    mark_db_corrupt(
                        path_key,
                        reason=f"quick_check: {details}",
                    )
                    # Do NOT run migrations against a corrupt DB —
                    # they will raise and mask the real error.
                # Always cache so we do not pay PRAGMA quick_check on
                # every subsequent connection open (sub-second on a
                # healthy DB, >1s on a large corrupt DB — the latter
                # would turn every retrieve() into a multi-second
                # hang). The background DBHealthMonitor re-checks
                # every 5 minutes so recovery after repair is picked
                # up without re-running the gate per-query. Tests
                # that recreate the DB file must call
                # reset_schema_init_cache().
                _SCHEMA_INITIALIZED_PATHS.add(path_key)
    
    # Register NIMA custom SQL functions (json_changed_fields) on every
    # connection so enrichment/NER code that uses get_unified_conn has them.
    from nima_core.storage.open import _json_changed_fields
    try:
        conn.create_function("json_changed_fields", 2, _json_changed_fields)
    except _stdlib_sqlite3.Error as exc:
        _log.warning("get_unified_conn: failed to register json_changed_fields: %s", exc)
    
    return conn


def _try_merge_graph_db(nima_db_path: str) -> None:
    """Auto-run migration 007 (merge memory_graph.db) on first connect. Non-fatal."""
    try:
        import importlib as _il
        _mod = _il.import_module("nima_core.storage.migrations.007_merge_memory_graph")
        result = _mod.run(nima_db_path)
        if result.get("merged"):
            _log.info("Auto-migration 007 (merge memory_graph.db): %s", result)
        else:
            skip_reason = result.get("skipped")
            if skip_reason in ("no_source_file", "already_migrated"):
                _log.debug("Auto-migration 007 skipped (expected): %s", skip_reason)
            else:
                _log.warning("Auto-migration 007 skipped (unexpected): %s", skip_reason)
    except Exception as exc:
        _log.warning("Auto-migration 007 could not run (non-fatal): %s", exc)


def _warn_if_nima_migrations_pending(db_path: str, conn: Any = None) -> None:
    """Emit a stderr warning when the standalone nima.db migration runner
    has pending migrations. Never raises — a failing check never blocks
    a connection, it just goes unreported. Call ``scripts/ops/run_nima_migrations.py``
    to apply.

    Pass *conn* (the already-open primary connection) so that get_pending
    reuses it instead of opening a second connection. A second connection
    closing triggers a WAL passive checkpoint that empties the WAL and
    breaks the primary connection's WAL write path.
    """
    try:
        # Lazy import to avoid circular dep at module load.
        from nima_core.storage.migrations.nima_runner import get_pending

        pending = get_pending(db_path, conn=conn)
        if pending:
            versions = ", ".join(f"{m.version:03d}" for m in pending)
            _log.warning(
                "nima.db at %s has %d pending migration(s): %s. "
                "Run `python scripts/ops/run_nima_migrations.py` to apply.",
                db_path, len(pending), versions,
            )
    except Exception as exc:
        # Never block a connection on a failed pending-check, but don't
        # silence the failure either — if get_pending() starts breaking
        # (e.g. runner import error, half-migrated schema), operators need
        # to see it surface somewhere.
        _log.debug(
            "pending-migration check failed for %s: %s", db_path, exc,
        )


_EDGES_COLUMN_MIGRATIONS = (
    ("relationship", "TEXT NOT NULL DEFAULT ''"),
    ("ner_source", "INTEGER DEFAULT 0"),
)

_MEMORY_NODE_COLUMN_MIGRATIONS = (
    ("workspace_path", "TEXT"),
    ("core_fact", "TEXT"),
    # extraction_status lifecycle: pending → in_progress → done | error
    # Owner: enrichment worker in server.py (_embed_nodes_sync + background scan).
    # No other process may write this column.
    ("extraction_status", "TEXT DEFAULT 'pending'"),
    # ner_status lifecycle: pending → in_progress → enriched | error
    # Owner: NER backfill in dream/consolidator.py + hub_ner_worker.py.
    # No other process may write this column.
    ("ner_status", "TEXT DEFAULT 'pending'"),
    ("topic", "TEXT"),
    ("affect_signal", "TEXT"),
    ("importance_hint", "REAL"),
    ("memory_type", "TEXT"),
    ("relationships", "TEXT"),
    ("entities", "TEXT"),
    # SOMNI-NIMA uncertainty-gated consolidation columns
    ("uncertainty", "REAL DEFAULT 0.5"),
    ("consolidation_epoch", "INTEGER DEFAULT 0"),
    ("last_consolidated", "INTEGER"),
    ("neighbor_mean_sim", "REAL"),
    # Brain-inspired spatial memory organization
    ("lobe", "TEXT"),      # Top-level domain (project/person/workspace)
    ("region", "TEXT"),    # Specific topic within lobe
    ("cortex", "TEXT"),    # Memory type class (facts/events/discoveries/preferences/advice)
    # MCP namespace + dedup + surface metadata — canonicalized from runtime-only state
    # namespace has NO column-level default to a specific user. A hardcoded
    # default ("lilu" or anything) would silently mistenant writes from
    # non-default users into another user's bucket. Every insert MUST pass
    # an explicit namespace; /memorize in api/server.py does this from
    # req.userId. An empty string surfaces mistakes fast instead of
    # cross-tenant leaking.
    ("namespace", "TEXT DEFAULT ''"),       # Per-user memory isolation boundary
    ("dedup_hash", "TEXT"),                 # namespace:hour_bucket:text hash for 1-hour dedup window
    ("session_context", "TEXT"),            # Free-form session tag (e.g. "mcp", "cli", "api")
    ("tags_json", "TEXT"),                  # JSON array of MCP-facing tags
    ("importance", "REAL DEFAULT 0.5"),     # MCP-supplied 0..1 importance override
    ("mcp_id", "TEXT"),                     # Claude Desktop-assigned correlation id
    # Federation columns (PR4)
    ("origin_node", "TEXT"),
    ("origin_local_id", "INTEGER"),
    ("federation_sync_status", "TEXT DEFAULT 'local'"),
    ("federation_retry_count", "INTEGER DEFAULT 0"),
    ("federation_next_retry_at", "INTEGER DEFAULT 0"),
    ("federation_last_error", "TEXT"),
    ("federation_forget_pending", "INTEGER DEFAULT 0"),
    ("hub_memory_id", "INTEGER"),
)


def _table_exists(conn: Any, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _migrate_memory_node_columns(conn: Any) -> None:
    """Add any missing columns to memory_nodes for forward-compatibility."""
    if not _table_exists(conn, "memory_nodes"):
        return

    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(memory_nodes)")}

    for col_name, column_sql in _MEMORY_NODE_COLUMN_MIGRATIONS:
        if col_name in existing_cols:
            continue
        try:
            sql = "ALTER TABLE memory_nodes ADD COLUMN " + col_name + " " + column_sql  # sourcery skip: avoid-sql-string-concat
            conn.execute(sql)  # sourcery skip: avoid-sql-string-concat
        except Exception:
            pass  # Column already exists or other benign error
    conn.commit()


def _migrate_edges_columns(conn: Any) -> None:
    """Add missing columns to memory_edges table for forward-compatibility."""
    if not _table_exists(conn, "memory_edges"):
        return

    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(memory_edges)")}

    for col_name, column_sql in _EDGES_COLUMN_MIGRATIONS:
        if col_name in existing_cols:
            continue
        try:
            sql = "ALTER TABLE memory_edges ADD COLUMN " + col_name + " " + column_sql  # sourcery skip: avoid-sql-string-concat
            conn.execute(sql)  # sourcery skip: avoid-sql-string-concat
        except _stdlib_sqlite3.OperationalError:
            pass  # Column already exists or other benign schema error
    conn.commit()


def _create_schema(conn: Any) -> None:
    """Create all tables if they don't exist."""
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript("""
        -- Core memory nodes
        CREATE TABLE IF NOT EXISTS memory_nodes (
            id INTEGER PRIMARY KEY,
            timestamp INTEGER,
            layer TEXT,
            text TEXT,
            summary TEXT,
            who TEXT,
            affect_json TEXT,
            session_key TEXT,
            conversation_id TEXT,
            turn_id TEXT,
            created_at INTEGER,  -- Unix epoch
            embedding BLOB,
            fe_score REAL,
            strength REAL,
            decay_rate REAL,
            last_accessed INTEGER,
            is_ghost INTEGER DEFAULT 0,
            dismissal_count INTEGER DEFAULT 0,
            themes TEXT,
            recall_total INTEGER DEFAULT 0,
            recall_successes INTEGER DEFAULT 0,
            bayes_confidence REAL DEFAULT 0.5,
            workspace_path TEXT,  -- NIMA 2.0: Project/workspace location
            core_fact TEXT,       -- Distilled one-sentence fact
            extraction_status TEXT DEFAULT 'pending',
            ner_status TEXT DEFAULT 'pending',
            topic TEXT,
            affect_signal TEXT,
            importance_hint REAL,
            memory_type TEXT,
            relationships TEXT,   -- JSON cache of extracted relationships
            entities TEXT,        -- JSON cache of extracted entities
            uncertainty REAL,               -- SOMNI: uncertainty score (0.0-1.0)
            consolidation_epoch INTEGER DEFAULT 0,  -- SOMNI: consolidation pass count
            last_consolidated INTEGER,       -- SOMNI: epoch ms of last consolidation
            neighbor_mean_sim REAL,          -- SOMNI: mean similarity to neighbors
            lobe TEXT,                       -- Brain-spatial: top-level domain
            region TEXT,                     -- Brain-spatial: specific topic within lobe
            cortex TEXT,                     -- Brain-spatial: memory type class
            namespace TEXT DEFAULT '',      -- MCP: per-user memory isolation boundary (must be passed explicitly; no hardcoded tenant default)
            dedup_hash TEXT,                 -- MCP: namespace:hour_bucket:text hash (1h dedup window)
            session_context TEXT,            -- MCP: free-form session tag ("mcp", "cli", "api")
            tags_json TEXT,                  -- MCP: JSON array of user-facing tags
            importance REAL DEFAULT 0.5,     -- MCP: 0..1 importance override
            mcp_id TEXT,                     -- MCP: Claude Desktop correlation id
            -- Federation columns (PR4)
            origin_node TEXT,
            origin_local_id INTEGER,
            federation_sync_status TEXT DEFAULT 'local',
            federation_retry_count INTEGER DEFAULT 0,
            federation_next_retry_at INTEGER DEFAULT 0,
            federation_last_error TEXT,
            federation_forget_pending INTEGER DEFAULT 0,
            hub_memory_id INTEGER,
            UNIQUE (origin_node, origin_local_id)
        );

        -- Semantic edges between memories
        CREATE TABLE IF NOT EXISTS memory_edges (
            id INTEGER PRIMARY KEY,
            source_id INTEGER REFERENCES memory_nodes(id),
            target_id INTEGER REFERENCES memory_nodes(id),
            relation TEXT,
            weight REAL DEFAULT 1.0,
            created_at INTEGER  -- Unix epoch
        );

        -- Turn-level conversation structure
        CREATE TABLE IF NOT EXISTS memory_turns (
            id INTEGER PRIMARY KEY,
            turn_id TEXT UNIQUE,
            input_node_id INTEGER REFERENCES memory_nodes(id) ON DELETE SET NULL,
            contemplation_node_id INTEGER REFERENCES memory_nodes(id) ON DELETE SET NULL,
            output_node_id INTEGER REFERENCES memory_nodes(id) ON DELETE SET NULL,
            timestamp INTEGER,
            affect_json TEXT,
            created_at INTEGER  -- Unix epoch
        );

        -- Full-text search index
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
            text, who, layer,
            content=memory_nodes,
            content_rowid=id,
            tokenize='unicode61'
        );

        -- FTS5 sync triggers for memory_nodes (external content table)
        CREATE TRIGGER IF NOT EXISTS memory_fts_ai AFTER INSERT ON memory_nodes BEGIN
            INSERT INTO memory_fts(rowid, text, who, layer) VALUES (new.id, new.text, new.who, new.layer);
        END;

        CREATE TRIGGER IF NOT EXISTS memory_fts_au AFTER UPDATE ON memory_nodes BEGIN
            INSERT INTO memory_fts(memory_fts, rowid, text, who, layer) VALUES ('delete', old.id, old.text, old.who, old.layer);
            INSERT INTO memory_fts(rowid, text, who, layer) VALUES (new.id, new.text, new.who, new.layer);
        END;

        CREATE TRIGGER IF NOT EXISTS memory_fts_ad AFTER DELETE ON memory_nodes BEGIN
            INSERT INTO memory_fts(memory_fts, rowid, text, who, layer) VALUES ('delete', old.id, old.text, old.who, old.layer);
        END;

        -- Bayesian confidence scores
        CREATE TABLE IF NOT EXISTS bayes_scores (
            node_id INTEGER PRIMARY KEY REFERENCES memory_nodes(id),
            prior REAL DEFAULT 0.5,
            likelihood REAL DEFAULT 1.0,
            posterior REAL DEFAULT 0.5,
            updated_at INTEGER  -- Unix epoch
        );

        -- Hebbian edge weights (matches hebbian_updater.py canonical schema)
        CREATE TABLE IF NOT EXISTS hebbian_edges (
            node_a         INTEGER NOT NULL,
            node_b         INTEGER NOT NULL,
            weight         REAL    NOT NULL DEFAULT 0.0,
            co_activations INTEGER NOT NULL DEFAULT 0,
            last_updated   TEXT,
            PRIMARY KEY (node_a, node_b)
        );

        -- User → group memberships for fail-closed multi-tenant retrieval
        -- (PR2a: scaffolds groups-as-namespaces; v1 leaves this table empty
        -- and resolve_read_namespaces() returns {user_id} only). The same
        -- schema is reused at the hub in the federation RFC §6 to map node
        -- identities into shared group namespaces.
        CREATE TABLE IF NOT EXISTS user_groups (
            user_id         TEXT NOT NULL,
            group_namespace TEXT NOT NULL,
            role            TEXT DEFAULT 'member',
            joined_at       TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (user_id, group_namespace)
        );

        CREATE INDEX IF NOT EXISTS idx_user_groups_user
            ON user_groups(user_id);

        -- Federation node admission registry (PR4: hub-side only)
        CREATE TABLE IF NOT EXISTS admission_keys (
            node_id TEXT PRIMARY KEY,
            ed25519_public_key TEXT NOT NULL,
            status TEXT DEFAULT 'active',
            admitted_at INTEGER NOT NULL,
            revoked_at INTEGER
        );

        CREATE INDEX IF NOT EXISTS idx_admission_keys_status
            ON admission_keys(status);

        -- Federation admission tokens (PR5): single-use tokens minted by
        -- the hub admin for a leaf operator. Persisted in the hub DB so a
        -- separate admin process (e.g., the mint CLI) can insert rows that
        -- the running hub server reads when consuming the token during
        -- /federation/admit. TTL is enforced by comparing expires_at at
        -- consume time; consumed_at goes non-null on first use.
        CREATE TABLE IF NOT EXISTS admission_tokens (
            token TEXT PRIMARY KEY,
            node_id_hint TEXT NOT NULL,
            expires_at INTEGER NOT NULL,  -- Unix epoch seconds
            consumed_at INTEGER            -- Unix epoch seconds; NULL until used
        );

        CREATE INDEX IF NOT EXISTS idx_admission_tokens_expires
            ON admission_tokens(expires_at);

        -- Federation pull cursor (PR6): a leaf tracks the highest
        -- hub_memory_id it has already pulled from each hub. The sync
        -- daemon's pull phase reads this cursor, asks the hub for
        -- memories with id > cursor, writes the returned rows into the
        -- local memory_nodes table (origin_node set, INSERT OR IGNORE
        -- via the unique index from PR4), then advances the cursor to
        -- the max id it actually wrote.
        CREATE TABLE IF NOT EXISTS federation_pull_cursor (
            hub_url TEXT PRIMARY KEY,
            last_hub_id INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER  -- Unix epoch seconds
        );

        -- Embedding cache
        CREATE TABLE IF NOT EXISTS embedding_cache (
            text_hash TEXT PRIMARY KEY,
            embedding BLOB NOT NULL,
            text_preview TEXT,
            created_at INTEGER NOT NULL,
            last_accessed INTEGER NOT NULL,
            hit_count INTEGER DEFAULT 0
        );

        -- Dream run metadata
        CREATE TABLE IF NOT EXISTS nima_dream_runs (
            id INTEGER PRIMARY KEY,
            session_id TEXT,
            started_at INTEGER,  -- Unix epoch
            ended_at INTEGER,    -- Unix epoch
            hours REAL,
            memories_processed INTEGER,
            patterns_found INTEGER,
            insights_generated INTEGER,
            top_domains TEXT,
            dominant_emotion TEXT,
            narrative TEXT,
            bot_name TEXT,
            created_at INTEGER   -- Unix epoch
        );

        -- Insights from dream analysis
        CREATE TABLE IF NOT EXISTS nima_insights (
            id TEXT PRIMARY KEY,
            type TEXT,
            content TEXT,
            confidence REAL,
            sources TEXT,
            domains TEXT,
            timestamp INTEGER,   -- Unix epoch
            importance REAL,
            bot_name TEXT,
            validated INTEGER DEFAULT 0,
            created_at INTEGER,  -- Unix epoch
            dream_run_id INTEGER REFERENCES nima_dream_runs(id) ON DELETE SET NULL
        );

        -- Patterns from dream analysis
        CREATE TABLE IF NOT EXISTS nima_patterns (
            id TEXT PRIMARY KEY,
            name TEXT,
            description TEXT,
            occurrences INTEGER DEFAULT 1,
            domains TEXT,
            examples TEXT,
            first_seen INTEGER,  -- Unix epoch
            last_seen INTEGER,   -- Unix epoch
            strength REAL DEFAULT 1.0,
            bot_name TEXT,
            created_at INTEGER,  -- Unix epoch
            dream_run_id INTEGER REFERENCES nima_dream_runs(id) ON DELETE SET NULL,
            source_insight_id TEXT REFERENCES nima_insights(id) ON DELETE SET NULL
        );

        -- Memory suppression / distillation
        CREATE TABLE IF NOT EXISTS nima_suppressed_memories (
            memory_id TEXT PRIMARY KEY,
            suppressed_at INTEGER,  -- Unix epoch
            reason TEXT,
            distillate TEXT,
            expires INTEGER          -- Unix epoch
        );

        -- Pruner run tracking
        CREATE TABLE IF NOT EXISTS nima_pruner_runs (
            id INTEGER PRIMARY KEY,
            timestamp INTEGER,  -- Unix epoch
            suppressed INTEGER,
            distilled INTEGER,
            total_registry_size INTEGER,
            bot_name TEXT
        );

        -- Lucid moment surfacing
        CREATE TABLE IF NOT EXISTS nima_lucid_moments (
            id INTEGER PRIMARY KEY,
            memory_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
            surfaced_at INTEGER,  -- Unix epoch
            bot_name TEXT
        );

        -- User profiles
        CREATE TABLE IF NOT EXISTS profiles (
            id INTEGER PRIMARY KEY,
            user_id TEXT UNIQUE,
            data_json TEXT,
            created_at INTEGER,  -- Unix epoch
            updated_at INTEGER   -- Unix epoch
        );

        -- Tool call memories (Phase 3)
        CREATE TABLE IF NOT EXISTS tool_call_memories (
            id INTEGER PRIMARY KEY,
            memory_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
            tool_name TEXT,
            tool_params TEXT,
            tool_result TEXT,
            success INTEGER DEFAULT 1,
            timestamp INTEGER,
            session_key TEXT,
            turn_id TEXT,
            created_at INTEGER  -- Unix epoch
        );

        -- NIMA 2.0: Knowledge Graph Entities (from KnowledgeMiner)
        -- created_at/updated_at are ISO-8601 TEXT; populated by upsert_entity.
        -- Kept nullable so migration 003 can ALTER-ADD them onto existing DBs
        -- without a mandatory backfill pass (upsert_entity writes on next touch).
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            type TEXT NOT NULL,
            attributes TEXT,
            first_seen INTEGER,
            last_seen INTEGER,
            occurrence_count INTEGER DEFAULT 1,
            workspace_path TEXT,
            created_at TEXT,
            updated_at TEXT
        );

        CREATE TABLE IF NOT EXISTS edges (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            target_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            relationship TEXT NOT NULL,
            weight REAL DEFAULT 1.0,
            fact TEXT,
            directed INTEGER DEFAULT 0,
            ner_source INTEGER DEFAULT 0,
            timestamp TEXT,
            UNIQUE(source_id, target_id, relationship)
        );

        -- NIMA 2.0: Temporal attribute history for entities
        CREATE TABLE IF NOT EXISTS entity_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
            version_number INTEGER NOT NULL,
            attributes TEXT,
            changed_fields TEXT,
            changed_by TEXT,
            change_reason TEXT,
            valid_from INTEGER NOT NULL,
            valid_to INTEGER,
            UNIQUE(entity_id, version_number)
        );

        -- NIMA 2.0: Junction table for memory-entity relationships
        CREATE TABLE IF NOT EXISTS memory_entities (
            memory_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
            entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
            extraction_confidence REAL DEFAULT 1.0,
            role TEXT,
            extracted_at INTEGER,
            enriched_at TEXT DEFAULT NULL,
            PRIMARY KEY (memory_id, entity_id)
        );

        -- NIMA 2.0: Knowledge Relations (from KnowledgeMiner relationships)
        CREATE TABLE IF NOT EXISTS knowledge_relations (
            id INTEGER PRIMARY KEY,
            source_entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
            target_entity_id INTEGER REFERENCES entities(id) ON DELETE CASCADE,
            relation TEXT NOT NULL,
            confidence REAL DEFAULT 1.0,
            memory_id INTEGER REFERENCES memory_nodes(id) ON DELETE CASCADE,
            first_seen INTEGER,
            occurrence_count INTEGER DEFAULT 1
        );

        -- NIMA 2.0: MemoryKernel structured data
        CREATE TABLE IF NOT EXISTS memory_kernels (
            memory_id INTEGER PRIMARY KEY REFERENCES memory_nodes(id) ON DELETE CASCADE,
            core_fact TEXT,
            memory_type TEXT,
            topic TEXT,
            importance_hint REAL,
            affect_signal TEXT,
            entities_json TEXT,
            relations_json TEXT,
            extracted_at INTEGER,
            extraction_latency_ms INTEGER
        );

        -- NIMA 2.0: NER extraction audit log
        CREATE TABLE IF NOT EXISTS ner_extraction_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id INTEGER,
            text_hash TEXT,
            entities_found INTEGER DEFAULT 0,
            relations_found INTEGER DEFAULT 0,
            model_used TEXT,
            latency_ms INTEGER,
            timestamp INTEGER,
            attempted_at INTEGER,
            status TEXT,
            error TEXT,
            entities_added INTEGER,
            relations_added INTEGER,
            confidence_avg REAL DEFAULT 1.0,
            person_count INTEGER DEFAULT 0,
            org_count INTEGER DEFAULT 0,
            location_count INTEGER DEFAULT 0,
            source_type TEXT DEFAULT 'episodic'
        );

        CREATE TABLE IF NOT EXISTS entity_processing_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            idempotent_key TEXT UNIQUE NOT NULL,
            entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            processed_at TEXT NOT NULL
        );

        -- Dream VSA vectors (AC-12)
        CREATE TABLE IF NOT EXISTS dream_vectors (
            session_id TEXT PRIMARY KEY,
            vector BLOB NOT NULL,
            created_at INTEGER NOT NULL
        );

        -- SOMNI consolidation run tracking
        CREATE TABLE IF NOT EXISTS somni_consolidation_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            phase TEXT NOT NULL,
            started_at INTEGER NOT NULL,
            ended_at INTEGER,
            memories_scored INTEGER DEFAULT 0,
            memories_selected INTEGER DEFAULT 0,
            memories_reactivated INTEGER DEFAULT 0,
            memories_integrated INTEGER DEFAULT 0,
            memories_stabilized INTEGER DEFAULT 0,
            uncertainty_threshold REAL,
            dream_memories_generated INTEGER DEFAULT 0,
            hebbian_edges_strengthened INTEGER DEFAULT 0,
            bot_name TEXT
        );

        -- Dream-generated memories
        CREATE TABLE IF NOT EXISTS dream_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_cluster TEXT NOT NULL,
            text TEXT NOT NULL,
            embedding BLOB,
            uncertainty REAL DEFAULT 0.3,
            layer TEXT DEFAULT 'dream',
            created_at INTEGER NOT NULL,
            consolidation_session TEXT,
            strength REAL DEFAULT 0.6
        );

        -- Affective Core: Memory affective tagging
        CREATE TABLE IF NOT EXISTS memory_affective_tags (
            memory_id INTEGER PRIMARY KEY REFERENCES memory_nodes(id) ON DELETE CASCADE,
            affect_vector TEXT NOT NULL,
            dominant_affect TEXT,
            intensity REAL,
            valence TEXT,
            created_at INTEGER
        );

        -- Affective Core: Entity affective profiles
        CREATE TABLE IF NOT EXISTS entity_affective_profiles (
            entity_id INTEGER PRIMARY KEY REFERENCES entities(id) ON DELETE CASCADE,
            affect_signature TEXT NOT NULL,
            contextual_signatures TEXT,
            total_interactions INTEGER DEFAULT 0,
            positive_ratio REAL DEFAULT 0.5,
            last_interaction INTEGER,
            updated_at INTEGER
        );

        -- Affective Core: Hebbian response pattern learning
        CREATE TABLE IF NOT EXISTS response_patterns (
            id INTEGER PRIMARY KEY,
            pattern_key TEXT UNIQUE,
            user_affect_sig TEXT,
            response_affect_sig TEXT,
            context_topic TEXT,
            occurrence_count INTEGER DEFAULT 0,
            positive_count INTEGER DEFAULT 0,
            total_engagement REAL DEFAULT 0.0,
            first_seen INTEGER,
            last_seen INTEGER
        );

        -- Indexes
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_layer ON memory_nodes(layer);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_timestamp ON memory_nodes(timestamp);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_who ON memory_nodes(who);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_workspace ON memory_nodes(workspace_path);
        CREATE INDEX IF NOT EXISTS idx_mn_lobe_region ON memory_nodes(lobe, region);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_namespace ON memory_nodes(namespace);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_namespace_dedup ON memory_nodes(namespace, dedup_hash);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_mcp_id ON memory_nodes(mcp_id);
        CREATE INDEX IF NOT EXISTS idx_mn_cortex ON memory_nodes(cortex);
        -- Composite (region, namespace) for thalamic spatial prefilter
        -- hitting region-only (no lobe) queries. Without this the
        -- planner falls back to the namespace-dedup covering index
        -- and does a 30k-row scan filtering on region.
        CREATE INDEX IF NOT EXISTS idx_mn_region_ns ON memory_nodes(region, namespace) WHERE region IS NOT NULL;
        -- Composite (cortex, namespace) for the same reason.
        CREATE INDEX IF NOT EXISTS idx_mn_cortex_ns ON memory_nodes(cortex, namespace) WHERE cortex IS NOT NULL;
        CREATE INDEX IF NOT EXISTS idx_memory_edges_source ON memory_edges(source_id);
        CREATE INDEX IF NOT EXISTS idx_memory_edges_target ON memory_edges(target_id);
        CREATE INDEX IF NOT EXISTS idx_tool_call_memories_turn ON tool_call_memories(turn_id);
        CREATE INDEX IF NOT EXISTS idx_tool_call_memories_tool ON tool_call_memories(tool_name);
        CREATE INDEX IF NOT EXISTS idx_embedding_cache_last_accessed ON embedding_cache(last_accessed);

        -- NIMA 2.0: Knowledge graph indexes
        CREATE INDEX IF NOT EXISTS idx_entities_name ON entities(name);
        CREATE INDEX IF NOT EXISTS idx_entities_type ON entities(type);
        CREATE INDEX IF NOT EXISTS idx_entities_name_type ON entities(name, type);
        CREATE INDEX IF NOT EXISTS idx_entities_workspace ON entities(workspace_path);
        CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);
        CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);
        CREATE INDEX IF NOT EXISTS idx_edges_relationship ON edges(relationship);
        CREATE INDEX IF NOT EXISTS idx_edges_ner_source ON edges(ner_source);
        CREATE INDEX IF NOT EXISTS idx_edges_timestamp ON edges(timestamp);
        CREATE INDEX IF NOT EXISTS idx_entity_versions_entity ON entity_versions(entity_id);
        CREATE INDEX IF NOT EXISTS idx_entity_versions_valid ON entity_versions(valid_from, valid_to);
        CREATE INDEX IF NOT EXISTS idx_memory_entities_memory ON memory_entities(memory_id);
        CREATE INDEX IF NOT EXISTS idx_memory_entities_entity ON memory_entities(entity_id);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_source ON knowledge_relations(source_entity_id);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_target ON knowledge_relations(target_entity_id);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_relation ON knowledge_relations(relation);
        CREATE INDEX IF NOT EXISTS idx_knowledge_relations_memory ON knowledge_relations(memory_id);
        CREATE INDEX IF NOT EXISTS idx_memory_kernels_type ON memory_kernels(memory_type);
        CREATE INDEX IF NOT EXISTS idx_memory_kernels_topic ON memory_kernels(topic);
        CREATE INDEX IF NOT EXISTS idx_memory_kernels_importance ON memory_kernels(importance_hint);
        CREATE INDEX IF NOT EXISTS idx_ner_log_timestamp ON ner_extraction_log(timestamp);
        CREATE INDEX IF NOT EXISTS idx_ner_log_memory_id ON ner_extraction_log(memory_id);
        CREATE INDEX IF NOT EXISTS idx_entity_processing_key ON entity_processing_log(idempotent_key);

        -- Affective Core: Indexes
        CREATE INDEX IF NOT EXISTS idx_mem_affect_dominant ON memory_affective_tags(dominant_affect);
        CREATE INDEX IF NOT EXISTS idx_mem_affect_intensity ON memory_affective_tags(intensity);
        CREATE INDEX IF NOT EXISTS idx_mem_affect_valence ON memory_affective_tags(valence);
        CREATE INDEX IF NOT EXISTS idx_entity_affect_updated ON entity_affective_profiles(updated_at);
        CREATE INDEX IF NOT EXISTS idx_response_patterns_key ON response_patterns(pattern_key);
        CREATE INDEX IF NOT EXISTS idx_response_patterns_topic ON response_patterns(context_topic);
    """)

    # Vector table — created separately (sqlite-vec syntax).
    # memory_id corresponds to memory_nodes(id), enforced by application.
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS memories_vec
        USING vec0(memory_id INTEGER PRIMARY KEY, embedding float[768])
    """)
    conn.commit()


@_writer
def store_episodic_memory(
    db_path: str,
    text: str,
    who: str = "capture",
    layer: str = "episodic",
    timestamp: Optional[int] = None,
    session_key: str = "",
    affect_json: Optional[str] = None,
    lobe: Optional[str] = None,
    region: Optional[str] = None,
    cortex: Optional[str] = None,
) -> int:
    """Store an episodic memory directly to the unified database.

    This is a convenience wrapper for capture_memory and CLI usage.

    Args:
        db_path: Path to the database file
        text: Memory content
        who: Source of the memory
        layer: Memory layer/type
        timestamp: Unix epoch timestamp (auto-generated if None)
        session_key: Session identifier
        affect_json: Optional affect/emotion JSON string
        lobe: Frontal Lobe (person/project context)
        region: Temporal Lobe (topic)
        cortex: Parietal Cortex (memory type)

    Returns:
        Memory ID on success, -1 on failure
    """
    import time as _time

    if timestamp is None:
        timestamp = int(_time.time() * 1000)

    conn = get_unified_conn(db_path)
    try:
        cursor = conn.execute(
            """INSERT INTO memory_nodes
               (timestamp, layer, text, who, affect_json, session_key, lobe, region, cortex)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (timestamp, layer, text, who, affect_json, session_key, lobe, region, cortex),
        )
        conn.commit()
        return cursor.lastrowid or -1
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@_writer
def insert_memory_vec(conn: Any, memory_id: int, embedding_blob: bytes) -> None:
    """Insert or update the vector index entry for a memory node.

    Called at store time so that every memory with an embedding gets a
    corresponding row in the ``memories_vec`` virtual table. sqlite_vec is
    a hard import requirement (see top of module), so this always executes.
    """
    conn.execute(
        "INSERT OR REPLACE INTO memories_vec (memory_id, embedding) VALUES (?, ?)",
        (memory_id, embedding_blob),
    )


def query_dream_vectors(
    conn: Any,
    query_vec: list[float],
    top_k: int = 5,
) -> list[dict]:
    """Find dream sessions most similar to *query_vec* via cosine similarity (AC-12).

    Returns a list of ``{"session_id": str, "similarity": float, "created_at": int}``
    ordered by descending similarity.
    """
    rows = conn.execute(
        "SELECT session_id, vector, created_at FROM dream_vectors ORDER BY created_at DESC LIMIT 100"
    ).fetchall()
    if not rows:
        return []

    scored: list[tuple[float, str, int]] = []
    q_dot = sum(x * x for x in query_vec) ** 0.5
    if q_dot == 0:
        return []

    for session_id, blob, created_at in rows:
        n = len(blob) // 4
        vec = list(struct.unpack(f"{n}f", blob))
        if len(vec) != len(query_vec):
            logger.debug(
                "Skipping dream vector %s: dimension mismatch (%d vs %d)",
                session_id, len(vec), len(query_vec),
            )
            continue
        dot = sum(a * b for a, b in zip(query_vec, vec))
        norm_v = sum(x * x for x in vec) ** 0.5
        sim = dot / (q_dot * norm_v) if norm_v > 0 else 0.0
        scored.append((sim, session_id, created_at))

    scored.sort(key=lambda t: -t[0])
    return [
        {"session_id": sid, "similarity": round(sim, 4), "created_at": ts}
        for sim, sid, ts in scored[:top_k]
    ]


def unified_retrieve(
    conn: Any,
    query_text: str,
    query_vec: list[float] | None,
    limit: int = 7,
) -> list[dict]:
    """Reciprocal Rank Fusion retrieval: vector + FTS combined."""
    if query_vec is not None:
        vec_bytes = struct.pack(f"{len(query_vec)}f", *query_vec)
        vec_rows = conn.execute(
            """
            SELECT memory_id, distance
            FROM memories_vec
            WHERE embedding MATCH ?
            ORDER BY distance
            LIMIT ?
            """,
            (vec_bytes, limit * 3),
        ).fetchall()
        vec_scores = {row[0]: row[1] for row in vec_rows}
    else:
        vec_scores = {}

    if query_text:
        fts_rows = conn.execute(
            """
            SELECT rowid, rank FROM memory_fts
            WHERE memory_fts MATCH ?
            ORDER BY rank
            LIMIT ?
            """,
            (query_text, limit * 3),
        ).fetchall()
        fts_scores = {row[0]: row[1] for row in fts_rows}
    else:
        fts_scores = {}

    # RRF fusion
    all_ids = set(vec_scores.keys()) | set(fts_scores.keys())
    if not all_ids:
        return []

    rrf_scores: dict[int, float] = {}
    vec_ranked = sorted(vec_scores.items(), key=lambda x: x[1])
    fts_ranked = sorted(fts_scores.items(), key=lambda x: x[1], reverse=True)
    for rank, (mid, _) in enumerate(vec_ranked):
        rrf_scores[mid] = rrf_scores.get(mid, 0) + 1.0 / (60 + rank + 1)
    for rank, (mid, _) in enumerate(fts_ranked):
        rrf_scores[mid] = rrf_scores.get(mid, 0) + 1.0 / (60 + rank + 1)

    top_ids = sorted(rrf_scores, key=rrf_scores.get, reverse=True)[:limit]  # type: ignore[arg-type]

    if not top_ids:
        return []

    # Validate all IDs are integers before using in the parameterized IN clause.
    # Values come from database rowid results (always int), but we enforce this
    # explicitly to prevent any future code path from passing untrusted data.
    int_ids = [int(mid) for mid in top_ids]
    placeholders = ",".join("?" * len(int_ids))
    rows = conn.execute(
        f"SELECT id, text, who, layer, fe_score FROM memory_nodes WHERE id IN ({placeholders})",  # noqa: S608
        int_ids,
    ).fetchall()

    return [
        {
            "id": r[0],
            "text": r[1],
            "who": r[2],
            "layer": r[3],
            "fe_score": r[4],
            "rrf_score": rrf_scores.get(r[0], 0),
        }
        for r in rows
    ]


def get_memories_by_entity(
    conn: Any,
    entity_name: str,
    entity_type: Optional[str] = None,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    """Find all memories that mention a specific entity."""
    if entity_type:
        rows = conn.execute(
            """SELECT mn.id, mn.text, mn.who, mn.timestamp,
                      COALESCE(mn.workspace_path, '') as workspace_path
               FROM memory_nodes mn
               JOIN memory_entities me ON me.memory_id = mn.id
               JOIN entities e ON e.id = me.entity_id
               WHERE e.name = ? AND e.type = ? AND mn.is_ghost = 0
               ORDER BY mn.timestamp DESC LIMIT ?""",
            (entity_name, entity_type, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT mn.id, mn.text, mn.who, mn.timestamp,
                      COALESCE(mn.workspace_path, '') as workspace_path
               FROM memory_nodes mn
               JOIN memory_entities me ON me.memory_id = mn.id
               JOIN entities e ON e.id = me.entity_id
               WHERE e.name = ? AND mn.is_ghost = 0
               ORDER BY mn.timestamp DESC LIMIT ?""",
            (entity_name, limit),
        ).fetchall()
    return [
        {"id": r[0], "text": r[1], "who": r[2], "timestamp": r[3], "workspace_path": r[4]}
        for r in rows
    ]


@_writer
def store_memory_affective_tag(
    conn: Any,
    memory_id: int,
    affect_vector: List[float],
    valence: str = "neutral",
) -> None:
    """Store affective tag for a memory at capture time.

    Args:
        conn: Database connection
        memory_id: The memory to tag
        affect_vector: 7D Panksepp affect vector [SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY]
        valence: "positive", "negative", or "neutral"
    """
    import json

    now = int(datetime.now().timestamp())

    # Determine dominant affect and intensity
    affects = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
    dominant_idx = int(max(range(7), key=lambda i: affect_vector[i]))
    dominant_affect = affects[dominant_idx]
    intensity = float(affect_vector[dominant_idx])

    conn.execute(
        """INSERT OR REPLACE INTO memory_affective_tags
           (memory_id, affect_vector, dominant_affect, intensity, valence, created_at)
           VALUES (?,?,?,?,?,?)""",
        (
            memory_id,
            json.dumps(affect_vector),
            dominant_affect,
            intensity,
            valence,
            now,
        ),
    )


def get_memory_affective_tag(conn: Any, memory_id: int) -> Optional[Dict[str, Any]]:
    """Retrieve affective tag for a memory."""
    import json

    row = conn.execute(
        """SELECT affect_vector, dominant_affect, intensity, valence, created_at
           FROM memory_affective_tags WHERE memory_id = ?""",
        (memory_id,),
    ).fetchone()

    if not row:
        return None

    return {
        "memory_id": memory_id,
        "affect_vector": json.loads(row[0]),
        "dominant_affect": row[1],
        "intensity": row[2],
        "valence": row[3],
        "created_at": row[4],
    }


def get_entity_affective_profile(conn: Any, entity_id: int) -> Optional[Dict[str, Any]]:
    """Retrieve affective profile for an entity."""
    import json

    row = conn.execute(
        """SELECT affect_signature, contextual_signatures, total_interactions,
                  positive_ratio, last_interaction, updated_at
           FROM entity_affective_profiles WHERE entity_id = ?""",
        (entity_id,),
    ).fetchone()

    if not row:
        return None

    return {
        "entity_id": entity_id,
        "affect_signature": json.loads(row[0]),
        "contextual_signatures": json.loads(row[1]) if row[1] else {},
        "total_interactions": row[2],
        "positive_ratio": row[3],
        "last_interaction": row[4],
        "updated_at": row[5],
    }


@_writer
def update_entity_affective_profile(
    conn: Any,
    entity_id: int,
    interaction_affect: List[float],
    outcome: str,
) -> None:
    """Update entity affective profile based on interaction (Hebbian learning)."""
    import json

    now = int(datetime.now().timestamp())

    # Learning rate based on outcome
    learning_rate = {"positive": 0.15, "neutral": 0.05, "negative": -0.10}.get(
        outcome, 0.05
    )

    # Get existing profile or create new
    existing = get_entity_affective_profile(conn, entity_id)

    if existing:
        # Update with moving average (pure Python, no numpy)
        old_sig = existing["affect_signature"]
        new_sig = [
            (1 - learning_rate) * old + learning_rate * new
            for old, new in zip(old_sig, interaction_affect)
        ]
        total = existing["total_interactions"] + 1

        # Update positive ratio
        if outcome == "positive":
            positive_ratio = (
                existing["total_interactions"] * existing["positive_ratio"] + 1
            ) / total
        elif outcome == "negative":
            positive_ratio = (
                existing["total_interactions"] * existing["positive_ratio"]
            ) / total
        else:
            positive_ratio = existing["positive_ratio"]

        conn.execute(
            """UPDATE entity_affective_profiles
               SET affect_signature = ?, total_interactions = ?, positive_ratio = ?,
                   last_interaction = ?, updated_at = ?
               WHERE entity_id = ?""",
            (
                json.dumps(new_sig),
                total,
                positive_ratio,
                now,
                now,
                entity_id,
            ),
        )
    else:
        # Create new profile
        total = 1
        positive_ratio = 1.0 if outcome == "positive" else 0.0

        conn.execute(
            """INSERT INTO entity_affective_profiles
               (entity_id, affect_signature, total_interactions, positive_ratio,
                last_interaction, updated_at)
               VALUES (?,?,?,?,?,?)""",
            (
                entity_id,
                json.dumps(interaction_affect),
                total,
                positive_ratio,
                now,
                now,
            ),
        )


def retrieve_affectively_resonant_memories(
    conn: Any,
    target_affect: List[float],
    top_k: int = 10,
    valence_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Retrieve memories that resonate with target affect (emotional similarity)."""
    import json

    # Get candidate memories
    query = """SELECT m.id, m.text, m.timestamp, m.who, mat.affect_vector
               FROM memory_nodes m
               JOIN memory_affective_tags mat ON m.id = mat.memory_id"""

    params: List[Any] = []
    if valence_filter:
        query += " WHERE mat.valence = ?"
        params.append(valence_filter)

    query += " ORDER BY m.timestamp DESC LIMIT 1000"

    rows = conn.execute(query, params).fetchall()

    scored = []

    # Pure Python cosine similarity (no numpy)
    target = target_affect
    target_norm = sum(x * x for x in target) ** 0.5

    for row in rows:
        memory_id, text, timestamp, who, affect_json = row
        memory_affect = json.loads(affect_json)

        # Cosine similarity
        dot_product = sum(t * m for t, m in zip(target, memory_affect))
        memory_norm = sum(x * x for x in memory_affect) ** 0.5
        similarity = dot_product / (target_norm * memory_norm + 1e-8)

        scored.append(
            {
                "id": memory_id,
                "text": text,
                "timestamp": timestamp,
                "who": who,
                "affect_match_score": float(similarity),
            }
        )

    scored.sort(key=lambda x: x["affect_match_score"], reverse=True)
    return scored[:top_k]


@_writer
def record_response_pattern(
    conn: Any,
    user_affect_sig: str,
    response_affect_sig: str,
    context_topic: str,
    outcome: str,
    engagement_score: float,
) -> None:
    """Record a response pattern for Hebbian learning."""
    now = int(datetime.now().timestamp())
    pattern_key = f"{user_affect_sig}-to-{response_affect_sig}-{context_topic}"

    # Check if pattern exists
    existing = conn.execute(
        """SELECT id, occurrence_count, positive_count, total_engagement
           FROM response_patterns WHERE pattern_key = ?""",
        (pattern_key,),
    ).fetchone()

    if existing:
        pattern_id, count, positive_count, total_eng = existing
        new_count = count + 1
        new_positive = positive_count + (1 if outcome == "positive" else 0)
        new_engagement = total_eng + engagement_score

        conn.execute(
            """UPDATE response_patterns
               SET occurrence_count = ?, positive_count = ?,
                   total_engagement = ?, last_seen = ?
               WHERE id = ?""",
            (new_count, new_positive, new_engagement, now, pattern_id),
        )
    else:
        positive_count = 1 if outcome == "positive" else 0
        conn.execute(
            """INSERT INTO response_patterns
               (pattern_key, user_affect_sig, response_affect_sig, context_topic,
                occurrence_count, positive_count, total_engagement, first_seen, last_seen)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (
                pattern_key,
                user_affect_sig,
                response_affect_sig,
                context_topic,
                1,
                positive_count,
                engagement_score,
                now,
                now,
            ),
        )


def get_optimal_response_pattern(
    conn: Any, user_affect_sig: str, context_topic: str
) -> Optional[Dict[str, Any]]:
    """Get the optimal response affect pattern for given user state and context."""
    rows = conn.execute(
        """SELECT response_affect_sig, occurrence_count, positive_count, total_engagement
           FROM response_patterns
           WHERE user_affect_sig = ? AND context_topic = ?
           ORDER BY occurrence_count DESC""",
        (user_affect_sig, context_topic),
    ).fetchall()

    if not rows:
        return None

    # Score by success rate and engagement
    best = None
    best_score = -1.0

    for row in rows:
        response_sig, count, positive, total_eng = row
        if count > 0:
            success_rate = positive / count
            avg_engagement = total_eng / count
            score = success_rate * 0.6 + avg_engagement * 0.4

            if score > best_score:
                best_score = score
                best = {
                    "response_affect_sig": response_sig,
                    "occurrence_count": count,
                    "success_rate": success_rate,
                    "avg_engagement": avg_engagement,
                }

    return best


def get_memory_ids_by_spatial(
    conn: Any,
    lobe: Optional[str] = None,
    region: Optional[str] = None,
    cortex: Optional[str] = None,
    namespaces: Optional[Set[str]] = None,
) -> Optional[Set[int]]:
    """Pre-filter memory IDs by brain-spatial metadata.

    Returns ``None`` when no filters are supplied (caller should use global
    search). Returns an empty set when filters match nothing.

    PR2a fail-closed (coderabbit PR #258 critical round 2): the
    optional ``namespaces`` set is required from any caller that
    needs tenant isolation. When provided, it's expanded into a
    ``namespace IN (?, ...)`` clause so cross-tenant IDs can't
    leak into the spatial pre-filter result. When None, the call
    runs unconstrained — this matches the legacy hook path that
    doesn't have a user_id — but the /retrieve API layer must
    always pass a non-None set.
    """
    if not any([lobe, region, cortex]):
        return None

    clauses: list[str] = ["is_ghost = 0"]
    params: list[Any] = []
    if lobe:
        clauses.append("lobe = ?")
        params.append(lobe)
    if region:
        clauses.append("region = ?")
        params.append(region)
    if cortex:
        clauses.append("cortex = ?")
        params.append(cortex)

    if namespaces:
        # Sentinel short-circuit: an admin-style call passes
        # {NAMESPACE_ADMIN_ALL} to bypass the tenant filter.
        from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL
        if NAMESPACE_ADMIN_ALL not in namespaces:
            sorted_ns = sorted(ns for ns in namespaces if ns)
            if sorted_ns:
                placeholders = ",".join("?" * len(sorted_ns))
                clauses.append(f"namespace IN ({placeholders})")
                params.extend(sorted_ns)

    where_clause = " AND ".join(clauses)  # sourcery skip: avoid-sql-string-concat
    sql = "SELECT id FROM memory_nodes WHERE " + where_clause  # sourcery skip: avoid-sql-string-concat
    rows = conn.execute(sql, params).fetchall()
    return {r[0] for r in rows}


def get_memories_by_response_pattern(
    conn: Any,
    user_affect_sig: str,
    limit: int = 10,
) -> List[int]:
    """Get memory IDs by response pattern matching."""
    pattern_rows = conn.execute(
        """SELECT response_affect_sig, context_topic, occurrence_count,
                  positive_count, total_engagement
           FROM response_patterns
           WHERE user_affect_sig = ?
           ORDER BY occurrence_count DESC, total_engagement DESC, last_seen DESC
           LIMIT ?""",
        (user_affect_sig, max(limit * 3, 10)),
    ).fetchall()

    if not pattern_rows:
        return []

    scored: Dict[int, Dict[str, float]] = {}
    candidate_limit = max(limit, 5)

    for response_sig, context_topic, count, positive, total_engagement in pattern_rows:
        if not response_sig or count <= 0:
            continue

        dominant_affect, _, intensity_text = response_sig.partition("-")
        if not dominant_affect:
            continue

        try:
            target_intensity = float(intensity_text or 0.0)
        except ValueError:
            target_intensity = 0.0

        success_rate = positive / count
        avg_engagement = total_engagement / count
        pattern_score = success_rate * 0.6 + avg_engagement * 0.4

        memory_rows = conn.execute(
            """SELECT mn.id,
                      mn.timestamp,
                      ABS(mat.intensity - ?) AS intensity_delta,
                      CASE
                          WHEN ? != '' AND LOWER(COALESCE(mk.topic, '')) = LOWER(?)
                          THEN 1
                          ELSE 0
                      END AS topic_match
               FROM memory_nodes mn
               JOIN memory_affective_tags mat ON mat.memory_id = mn.id
               LEFT JOIN memory_kernels mk ON mk.memory_id = mn.id
               WHERE mn.is_ghost = 0
                 AND (mn.layer = 'output' OR mn.who = 'self')
                 AND mat.dominant_affect = ?
               ORDER BY topic_match DESC, intensity_delta ASC, mn.timestamp DESC
               LIMIT ?""",
            (
                target_intensity,
                context_topic or "",
                context_topic or "",
                dominant_affect,
                candidate_limit,
            ),
        ).fetchall()

        for rank, (memory_id, timestamp, intensity_delta, topic_match) in enumerate(
            memory_rows
        ):
            intensity_bonus = max(0.0, 1.0 - float(intensity_delta)) * 0.2
            topic_bonus = 0.2 if topic_match else 0.0
            rank_bonus = 0.05 / (rank + 1)
            score = pattern_score + intensity_bonus + topic_bonus + rank_bonus

            existing = scored.get(memory_id)
            if existing is None or score > existing["score"]:
                scored[memory_id] = {
                    "score": score,
                    "timestamp": float(timestamp or 0),
                }

    ranked = sorted(
        scored.items(),
        key=lambda item: (item[1]["score"], item[1]["timestamp"]),
        reverse=True,
    )
    return [memory_id for memory_id, _ in ranked[:limit]]


# ---------------------------------------------------------------------------
# Darwinism support — memory deduplication queries
# ---------------------------------------------------------------------------


def fetch_candidate_memories(
    conn: Any,
    min_text_length: int,
    limit: int = 500,
) -> List[Dict[str, Any]]:
    """Fetch memory candidates with embeddings for darwinian deduplication.

    Returns dicts with keys: id, embedding, text, strength, uncertainty.
    Uses column indices to avoid row_factory incompatibility between
    sqlite3.Connection and sqlean.dbapi2.Connection.
    """
    cursor = conn.execute(
        """
        SELECT id, embedding, text, strength,
               COALESCE(uncertainty, 0.5) as uncertainty
        FROM memory_nodes
        WHERE is_ghost = 0
          AND strength > 0.1
          AND embedding IS NOT NULL
          AND LENGTH(COALESCE(text, '')) >= ?
        ORDER BY RANDOM()
        LIMIT ?
        """,
        (min_text_length, limit),
    )
    rows = cursor.fetchall()
    return [
        {
            "id": int(row[0]),
            "embedding": row[1],
            "text": str(row[2] or ""),
            "strength": float(row[3] or 1.0),
            "uncertainty": float(row[4]),
        }
        for row in rows
    ]


@_writer
def ghost_memories(
    conn: Any,
    loser_ids: List[int],
    survivor_id: int,
) -> None:
    """Mark memories as ghosted (merged into survivor)."""
    if not loser_ids:
        return
    placeholders = ",".join("?" * len(loser_ids))
    ghost_text = f"[Ghosted: Merged into {survivor_id}]"
    conn.execute(
        f"""
        UPDATE memory_nodes
        SET is_ghost = 1,
            text = ?,
            strength = 0.0
        WHERE id IN ({placeholders})
        """,  # noqa: S608
        [ghost_text] + loser_ids,
    )
    # Remove ghosted entries from vector index so they don't appear in searches
    conn.execute(
        f"DELETE FROM memories_vec WHERE memory_id IN ({placeholders})",  # noqa: S608
        loser_ids,
    )


@_writer
def boost_survivor(
    conn: Any,
    memory_id: int,
    new_strength: float,
) -> None:
    """Update survivor memory's strength and last_accessed timestamp."""
    now_ms = int(time.time() * 1000)
    conn.execute(
        """
        UPDATE memory_nodes
        SET strength = ?, last_accessed = ?
        WHERE id = ?
        """,
        (new_strength, now_ms, memory_id),
    )


# ---------------------------------------------------------------------------
# Graph Repository support — entity/edge operations
# ---------------------------------------------------------------------------


@_writer
def clear_graph(conn: Any) -> None:
    """Clear all graph data (entities, edges, memory_entities)."""
    conn.execute("DELETE FROM memory_entities")
    conn.execute("DELETE FROM edges")
    conn.execute("DELETE FROM entities")
    conn.execute("DELETE FROM ner_extraction_log")
    conn.commit()


def get_graph_entity(conn: Any, entity_id: int) -> Optional[Dict[str, Any]]:
    """Get entity by ID."""
    import json as _json
    row = conn.execute(
        "SELECT id, name, type, attributes, first_seen, last_seen, occurrence_count FROM entities WHERE id = ?",
        (entity_id,),
    ).fetchone()
    if not row:
        return None
    return {
        "id": row[0],
        "name": row[1],
        "type": row[2],
        "attributes": _json.loads(row[3]) if row[3] else {},
        "first_seen": row[4],
        "last_seen": row[5],
        "occurrence_count": row[6],
    }


def get_graph_stats(conn: Any) -> Dict[str, int]:
    """Get graph statistics."""
    entity_count = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    edge_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
    return {"entities": entity_count, "edges": edge_count}


def get_unenriched_memory_entities(conn: Any, limit: int = 50) -> List[int]:
    """Get memory IDs that need NER enrichment.

    Returns memories that either have no linked entity rows at all (never
    processed) or have linked rows where enriched_at IS NULL.
    """
    rows = conn.execute(
        """
        SELECT DISTINCT mn.id
        FROM memory_nodes mn
        LEFT JOIN memory_entities me ON me.memory_id = mn.id
        WHERE mn.is_ghost = 0
          AND (me.memory_id IS NULL OR me.enriched_at IS NULL)
        ORDER BY mn.id
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [int(row[0]) for row in rows]


@_writer
def link_memory_to_entity(
    conn: Any,
    memory_id: int,
    entity_id: int,
    role: str,
) -> bool:
    """Link a memory to an entity."""
    try:
        conn.execute(
            """
            INSERT OR IGNORE INTO memory_entities (memory_id, entity_id, role, enriched_at)
            VALUES (?, ?, ?, NULL)
            """,
            (memory_id, entity_id, role),
        )
        return True
    except Exception:
        return False


@_writer
def log_extraction(
    conn: Any,
    memory_id: int,
    text_hash: str,
    entities_found: int,
    relations_found: int,
    model_used: str,
    latency_ms: int,
    status: str,
    error: Optional[str] = None,
    entities_added: int = 0,
    relations_added: int = 0,
    confidence_avg: float = 1.0,
    person_count: int = 0,
    org_count: int = 0,
    location_count: int = 0,
) -> None:
    """Log NER extraction attempt.

    Falls back to a minimal insert (memory_id, status, timestamp) when the
    table is missing optional columns (e.g. older deployments that haven't
    run repair_ner_log.py yet), so a schema mismatch never fails the caller.
    """
    now = int(time.time())
    try:
        conn.execute(
            """
            INSERT INTO ner_extraction_log
            (memory_id, text_hash, entities_found, relations_found, model_used,
             latency_ms, timestamp, attempted_at, status, error, entities_added,
             relations_added, confidence_avg, person_count, org_count, location_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                memory_id, text_hash, entities_found, relations_found, model_used,
                latency_ms, now, now, status, error, entities_added, relations_added,
                confidence_avg, person_count, org_count, location_count,
            ),
        )
    except Exception as _full_err:
        logger.debug(
            "log_extraction full insert failed (%s); falling back to minimal log", _full_err
        )
        try:
            conn.execute(
                """
                INSERT INTO ner_extraction_log (memory_id, text_hash, status, timestamp, attempted_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (memory_id, text_hash or "", status, now, now),
            )
        except Exception as _min_err:
            logger.warning("log_extraction minimal fallback also failed: %s", _min_err)


@_writer
def mark_enriched(conn: Any, memory_id: int) -> None:
    """Mark a memory as enriched."""
    now = datetime.now().isoformat()
    conn.execute(
        """
        UPDATE memory_entities
        SET enriched_at = ?
        WHERE memory_id = ? AND enriched_at IS NULL
        """,
        (now, memory_id),
    )


@_writer
def upsert_entity(
    conn: Any,
    name: str,
    entity_type: str,
    extraction_method: str = "keyword",
    attributes: Optional[Dict[str, Any]] = None,
) -> Tuple[int, bool]:
    """Upsert an entity and return (entity_id, is_new)."""
    import json as _json
    from datetime import datetime, timezone
    now = int(time.time())
    now_iso = datetime.now(timezone.utc).isoformat()
    name_lower = name.lower().strip()

    row = conn.execute(
        "SELECT id FROM entities WHERE name = ? AND type = ?",
        (name_lower, entity_type),
    ).fetchone()

    if row:
        entity_id = int(row[0])
        conn.execute(
            """
            UPDATE entities
            SET occurrence_count = occurrence_count + 1,
                last_seen = ?,
                attributes = COALESCE(?, attributes),
                updated_at = ?
            WHERE id = ?
            """,
            (now, _json.dumps(attributes) if attributes else None, now_iso, entity_id),
        )
        return entity_id, False

    cursor = conn.execute(
        """
        INSERT INTO entities
        (name, type, attributes, first_seen, last_seen, occurrence_count, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (name_lower, entity_type, _json.dumps(attributes) if attributes else None, now, now, now_iso, now_iso),
    )
    return int(cursor.lastrowid), True


@_writer
def upsert_edge(
    conn: Any,
    source_id: int,
    target_id: int,
    relationship: str,
    fact: Optional[str] = None,
    directed: bool = False,
    ner_source: Optional[str] = None,
) -> bool:
    """Upsert an edge between entities."""
    edge_source = source_id
    edge_target = target_id
    if not directed and edge_source > edge_target:
        edge_source, edge_target = edge_target, edge_source

    existing = conn.execute(
        """
        SELECT id FROM edges
        WHERE source_id = ? AND target_id = ? AND relationship = ?
        """,
        (edge_source, edge_target, relationship),
    ).fetchone()

    if existing:
        conn.execute(
            """
            UPDATE edges
            SET weight = weight + 1,
                fact = COALESCE(?, fact),
                ner_source = ?
            WHERE id = ?
            """,
            (fact, 1 if ner_source else 0, existing[0]),
        )
    else:
        conn.execute(
            """
            INSERT INTO edges
            (source_id, target_id, relationship, weight, fact, directed, ner_source, timestamp)
            VALUES (?, ?, ?, 1, ?, ?, ?, ?)
            """,
            (
                edge_source, edge_target, relationship, fact,
                1 if directed else 0, 1 if ner_source else 0,
                datetime.now().isoformat(),
            ),
        )
    return True


def get_connected_entities(
    conn: Any,
    entity_id: int,
    limit: int = 15,
) -> List[Dict[str, Any]]:
    """Get entities connected to the given entity."""
    rows = conn.execute(
        """
        SELECT e.id, e.name, e.type, ed.weight, ed.relationship
        FROM edges AS ed
        JOIN entities AS e ON (
            CASE WHEN ed.source_id = ? THEN ed.target_id ELSE ed.source_id END = e.id
        )
        WHERE ed.source_id = ? OR ed.target_id = ?
        ORDER BY ed.weight DESC
        LIMIT ?
        """,
        (entity_id, entity_id, entity_id, limit),
    ).fetchall()

    return [
        {"id": row[0], "name": row[1], "type": row[2], "weight": row[3], "relationship": row[4]}
        for row in rows
    ]
