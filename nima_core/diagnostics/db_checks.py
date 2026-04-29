"""Database health checks: file existence, integrity, pragmas, schema, locks, coverage.

These checks replace the 17+ raw ``sqlite3.connect`` calls that used to live
inline in ``scripts/doctor.sh``. Every connection here goes through
:func:`nima_core.storage.open_nima_db` which applies the canonical safety
pragmas (WAL, busy_timeout, synchronous=NORMAL, foreign_keys=ON, sqlite_vec).

That matters: doctor's old inline ``import sqlite3; sqlite3.connect(path)``
calls didn't carry busy_timeout, so doctor itself caused the lock contention
it was supposed to diagnose when run alongside the live gateway.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from nima_core.config import NIMA_DB_PATH
from nima_core.storage.open import open_nima_db

from . import check
from .types import CheckResult, Status

_CATEGORY = "database"


def _db_path() -> Path:
    """Return the active nima.db path as a Path."""
    return Path(NIMA_DB_PATH).expanduser()


# ---------------------------------------------------------------------------
# db.exists — the file is present and non-empty
# ---------------------------------------------------------------------------
@check("db.exists")
def _db_exists() -> CheckResult:
    path = _db_path()
    if not path.exists():
        return CheckResult(
            name="db.exists",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"nima.db not found at {path}",
            fix_hint=(
                "Run `python3 -m nima_core.storage.migrations.nima_runner` "
                "to bootstrap the schema, or invoke the setup CLI."
            ),
            metadata={"path": str(path)},
        )
    size = path.stat().st_size
    if size == 0:
        return CheckResult(
            name="db.exists",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"nima.db at {path} is empty (size=0)",
            fix_hint=(
                "Re-run the migration runner — an empty file means the "
                "schema bootstrap was interrupted."
            ),
            metadata={"path": str(path), "size_bytes": 0},
        )
    return CheckResult(
        name="db.exists",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"{path} ({size:,} bytes)",
        metadata={"path": str(path), "size_bytes": size},
    )


# ---------------------------------------------------------------------------
# db.integrity — PRAGMA quick_check should return ok
# ---------------------------------------------------------------------------
@check("db.integrity")
def _db_integrity() -> CheckResult:
    path = _db_path()
    if not path.exists():
        return CheckResult(
            name="db.integrity",
            category=_CATEGORY,
            status=Status.SKIP,
            summary="db.exists must pass first",
            metadata={"path": str(path)},
        )
    try:
        with open_nima_db(readonly=True) as conn:
            rows = conn.execute("PRAGMA quick_check").fetchall()
    except Exception as exc:  # noqa: BLE001 — sqlean wraps DatabaseError
        return CheckResult(
            name="db.integrity",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"quick_check raised {type(exc).__name__}",
            detail=str(exc),
            fix_hint=(
                "DB may be corrupt. Restore from a recent backup before any "
                "further writes — sqlite cannot reliably recover in place."
            ),
        )

    # quick_check returns a single row 'ok' on a healthy DB; otherwise one row
    # per detected error.
    if len(rows) == 1 and (rows[0][0] or "").strip().lower() == "ok":
        return CheckResult(
            name="db.integrity",
            category=_CATEGORY,
            status=Status.OK,
            summary="quick_check returned ok",
        )
    detail_lines = [str(r[0]) for r in rows[:20]]
    if len(rows) > 20:
        detail_lines.append(f"… ({len(rows) - 20} more)")
    return CheckResult(
        name="db.integrity",
        category=_CATEGORY,
        status=Status.ERROR,
        summary=f"quick_check reported {len(rows)} issue(s)",
        detail="\n".join(detail_lines),
        fix_hint=(
            "Stop writes immediately, restore from a backup, then run "
            "`PRAGMA integrity_check` for full forensic detail."
        ),
        metadata={"issue_count": len(rows)},
    )


# ---------------------------------------------------------------------------
# db.pragmas — verify the canonical safety pragmas are applied
# ---------------------------------------------------------------------------

# Required pragma values. open_nima_db sets these on every connection; this
# check verifies they actually took effect at the file level (WAL is sticky)
# or per-connection (the others). Mismatch indicates someone opened the DB
# with a raw connection and changed durability.
_REQUIRED_PRAGMAS: Dict[str, Tuple[str, ...]] = {
    # journal_mode: persisted in the DB header. Must be WAL.
    "journal_mode": ("wal",),
    # foreign_keys: per-connection, but open_nima_db always enables it.
    "foreign_keys": ("1",),
    # synchronous: NORMAL (1) is what open_nima_db sets; FULL (2) is also fine
    # if someone explicitly hardened.
    "synchronous": ("1", "2"),
}


@check("db.pragmas")
def _db_pragmas() -> CheckResult:
    path = _db_path()
    if not path.exists():
        return CheckResult(
            name="db.pragmas",
            category=_CATEGORY,
            status=Status.SKIP,
            summary="db.exists must pass first",
        )
    try:
        with open_nima_db(readonly=True) as conn:
            facts: Dict[str, Any] = {}
            for pragma in (
                "journal_mode",
                "synchronous",
                "foreign_keys",
                "busy_timeout",
                "mmap_size",
                "cache_size",
            ):
                row = conn.execute(f"PRAGMA {pragma}").fetchone()
                facts[pragma] = row[0] if row else None
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            name="db.pragmas",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"PRAGMA reads raised {type(exc).__name__}",
            detail=str(exc),
        )

    issues: List[str] = []
    for name, allowed in _REQUIRED_PRAGMAS.items():
        actual = str(facts.get(name, "")).lower()
        if actual not in allowed:
            issues.append(
                f"{name}={facts.get(name)!r} (expected one of: {', '.join(allowed)})"
            )
    busy = facts.get("busy_timeout") or 0
    try:
        busy_ms = int(busy)
    except (TypeError, ValueError):
        busy_ms = 0
    if busy_ms < 1000:
        issues.append(f"busy_timeout={busy_ms}ms is below the 1000ms floor")

    if issues:
        return CheckResult(
            name="db.pragmas",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"{len(issues)} pragma(s) are not the canonical values",
            detail="\n".join(issues),
            fix_hint=(
                "All connections must go through nima_core.storage.open_nima_db. "
                "Grep for `sqlite3.connect(` and `sqlean.connect(` in the repo — "
                "any hits outside nima_core.storage are bugs."
            ),
            metadata=facts,
        )
    return CheckResult(
        name="db.pragmas",
        category=_CATEGORY,
        status=Status.OK,
        summary=(
            f"journal={facts['journal_mode']} sync={facts['synchronous']} "
            f"fk={facts['foreign_keys']} busy={facts['busy_timeout']}ms"
        ),
        metadata=facts,
    )


# ---------------------------------------------------------------------------
# db.schema_version — pending migrations should be zero
# ---------------------------------------------------------------------------
@check("db.schema_version")
def _db_schema_version() -> CheckResult:
    path = _db_path()
    if not path.exists():
        return CheckResult(
            name="db.schema_version",
            category=_CATEGORY,
            status=Status.SKIP,
            summary="db.exists must pass first",
        )
    try:
        from nima_core.storage.migrations import nima_runner
    except ImportError as exc:
        return CheckResult(
            name="db.schema_version",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"cannot import nima_runner: {exc}",
            fix_hint="Re-install nima_core: `uv pip install -e .`",
        )

    # Reuse a canonical open_nima_db readonly connection — the runner's
    # path-based fallback would open a secondary stdlib sqlite3 handle
    # that races the live WAL writer.
    try:
        with open_nima_db(readonly=True) as conn:
            pending = nima_runner.get_pending(conn=conn)
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            name="db.schema_version",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"migration check raised {type(exc).__name__}",
            detail=str(exc),
        )

    total = len(nima_runner._MIGRATIONS)  # noqa: SLF001 — package-private registry
    pending_versions = [m.version for m in pending]
    if pending:
        return CheckResult(
            name="db.schema_version",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=(
                f"{len(pending_versions)} pending migration(s): "
                f"{pending_versions}"
            ),
            fix_hint=(
                "Apply pending migrations: "
                "`python3 -m nima_core.storage.migrations.nima_runner`. "
                "(P1 will wire this into API server startup automatically.)"
            ),
            metadata={"pending": pending_versions, "total": total},
        )
    return CheckResult(
        name="db.schema_version",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"all {total} migration(s) applied",
        metadata={"pending": [], "total": total},
    )


# ---------------------------------------------------------------------------
# db.lock_state — writer_lock is unheld or held by a live process
# ---------------------------------------------------------------------------
@check("db.lock_state")
def _db_lock_state() -> CheckResult:
    """Ensure the advisory writer-lock isn't pinned by a dead process.

    open_nima_db's writer_lock is a POSIX flock on ``$NIMA_HOME/locks/writer.lock``.
    flock is auto-released on process death — but on macOS/Linux the file
    itself persists, so we check whether the current contents reference a
    PID that's still alive. A dead-PID lock file is never an actual flock
    (kernel released it), but its presence usually means an ops script
    crashed mid-write and operators should know.
    """
    nima_home = Path(os.environ.get("NIMA_HOME", str(Path.home() / ".nima"))).expanduser()
    lock_file = nima_home / "locks" / "writer.lock"
    if not lock_file.exists():
        return CheckResult(
            name="db.lock_state",
            category=_CATEGORY,
            status=Status.OK,
            summary="writer.lock not present (no recent writer)",
        )
    try:
        contents = lock_file.read_text(errors="replace").strip()
    except OSError as exc:
        return CheckResult(
            name="db.lock_state",
            category=_CATEGORY,
            status=Status.WARN,
            summary=f"could not read writer.lock: {exc}",
        )
    pid: Optional[int] = None
    for tok in contents.split():
        try:
            pid = int(tok)
            break
        except ValueError:
            continue
    if pid is None:
        return CheckResult(
            name="db.lock_state",
            category=_CATEGORY,
            status=Status.OK,
            summary="writer.lock present but contains no PID (advisory only)",
            metadata={"path": str(lock_file)},
        )
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return CheckResult(
            name="db.lock_state",
            category=_CATEGORY,
            status=Status.WARN,
            summary=f"writer.lock references dead PID {pid}",
            detail=(
                "The kernel already released the flock; the file is a leftover "
                "marker. Safe to delete after confirming no in-flight writer."
            ),
            fix_hint=f"rm {lock_file}",
            metadata={"path": str(lock_file), "stale_pid": pid},
        )
    except PermissionError:
        # PID exists but is owned by another user. Still alive, so OK.
        return CheckResult(
            name="db.lock_state",
            category=_CATEGORY,
            status=Status.OK,
            summary=f"writer.lock held by live PID {pid} (other user)",
            metadata={"path": str(lock_file), "pid": pid},
        )
    return CheckResult(
        name="db.lock_state",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"writer.lock held by live PID {pid}",
        metadata={"path": str(lock_file), "pid": pid},
    )


# ---------------------------------------------------------------------------
# db.enrichment_coverage — informational metric on memory enrichment
# ---------------------------------------------------------------------------
@check("db.enrichment_coverage")
def _db_enrichment_coverage() -> CheckResult:
    """Report what fraction of memories have core_fact populated.

    This is informational only — low coverage is a backfill state, not a
    health failure. Operators use it to gauge whether the enrichment worker
    is keeping up.
    """
    path = _db_path()
    if not path.exists():
        return CheckResult(
            name="db.enrichment_coverage",
            category=_CATEGORY,
            status=Status.SKIP,
            summary="db.exists must pass first",
        )
    try:
        with open_nima_db(readonly=True) as conn:
            total = conn.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0]
            enriched = conn.execute(
                "SELECT COUNT(*) FROM memory_nodes "
                "WHERE core_fact IS NOT NULL AND core_fact != ''"
            ).fetchone()[0]
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            name="db.enrichment_coverage",
            category=_CATEGORY,
            status=Status.WARN,
            summary=f"coverage query raised {type(exc).__name__}",
            detail=str(exc),
        )
    if total == 0:
        return CheckResult(
            name="db.enrichment_coverage",
            category=_CATEGORY,
            status=Status.OK,
            summary="memory_nodes is empty (fresh install)",
            metadata={"total": 0, "enriched": 0, "pct": 0.0},
        )
    pct = 100.0 * enriched / total
    return CheckResult(
        name="db.enrichment_coverage",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"{enriched:,} / {total:,} memories enriched ({pct:.1f}%)",
        metadata={"total": total, "enriched": enriched, "pct": round(pct, 2)},
    )
