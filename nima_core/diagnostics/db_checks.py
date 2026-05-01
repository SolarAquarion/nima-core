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
    # Delegate parsing to the canonical reader so doctor follows the
    # same JSON-or-legacy-bare-int rules writer_lock itself uses. Fixes
    # a regression where the doctor's old whitespace-tokenize parser
    # never extracted a PID from the new JSON identity blob.
    from nima_core.storage.open import _read_holder
    try:
        holder = _read_holder(lock_file)
    except OSError as exc:
        return CheckResult(
            name="db.lock_state",
            category=_CATEGORY,
            status=Status.WARN,
            summary=f"could not read writer.lock: {exc}",
        )
    pid: Optional[int] = holder.get("pid") if holder else None
    # Mirror the canonical holder contract from _classify_holder: only
    # positive non-bool ints are a valid PID. Defensive in case the
    # lock file was forged by a script bypassing the canonical writer.
    # Without this, a `{"pid": -5}` blob would reach os.kill(-5, 0),
    # which on POSIX has process-group semantics — undefined for a
    # liveness probe.
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        pid = None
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
# db.who_attribution — health check for the `who` author column
# ---------------------------------------------------------------------------
#
# After the PR that introduced canonical `who` resolution and federation
# round-trip preservation, the `who` column should be populated for nearly
# every recent memory with one of:
#   - the bot's name (lilu, korben, ruby, ...)
#   - a coding agent (claude-code, codex)
#   - the human owner (david, melissa, ...)
#
# Any non-trivial fraction of `self`/`user`/`unknown`/empty values in
# RECENT memories indicates the resolver regressed or a writer code path
# is bypassing the plugin. We sample the last 14 days because older drift
# is historical and should be cleaned with scripts/ops/canonicalize_who.py
# rather than failing the live gate.

# Aligned with scripts/ops/canonicalize_who.py: the diagnostic must count
# the same drift surface the backfill rewrites. Includes "assistant"/
# "Assistant" (bot-side aliases) and "USER" (uppercase human) which the
# initial version of this constant missed.
_WHO_PLACEHOLDERS = (
    "self", "Self", "SELF",
    "assistant", "Assistant",
    "user", "User", "USER",
    "unknown", "Unknown",
)
# % of recent rows with placeholder/empty `who` above which we WARN.
_WHO_DRIFT_WARN_PCT = 5.0
# % above which we ERROR — at this point recall attribution is meaningfully broken.
_WHO_DRIFT_ERROR_PCT = 20.0

# created_at scale handling. memory_nodes mixes seconds and milliseconds:
# the openclaw plugin stamps Date.now() (ms), federation pulls preserve
# ms, but a few legacy paths still write strftime('%s','now') (sec). Use
# a CASE expression so the 14-day cutoff is correct against either scale.
# 9_999_999_999 is the seconds-vs-ms watershed (Sat Nov 20 2286).
_CREATED_AT_SEC = (
    "(CASE WHEN created_at > 9999999999 THEN created_at / 1000 "
    "ELSE created_at END)"
)


@check("db.who_attribution")
def _db_who_attribution() -> CheckResult:
    """Sample recent memories and flag if `who` is too often a placeholder."""
    path = _db_path()
    if not path.exists():
        return CheckResult(
            name="db.who_attribution",
            category=_CATEGORY,
            status=Status.SKIP,
            summary="db.exists must pass first",
        )
    placeholder_set = set(_WHO_PLACEHOLDERS)
    placeholder_set.add("")  # Treat empty string the same as the named placeholders.
    # Query the placeholder count via a parameterised IN clause built from
    # the constant tuple — no string concatenation of user data, so the
    # f-string is purely structural.
    in_params = ",".join("?" * len(placeholder_set))
    placeholders_list = list(placeholder_set)
    try:
        # Pass `_db_path()` explicitly so a monkeypatched NIMA_DB_PATH in
        # tests (or a multi-DB deployment) routes us to the right file —
        # without it, open_nima_db() falls back to the path captured by
        # unified_db at IMPORT time, which can't be redirected after.
        with open_nima_db(_db_path(), readonly=True) as conn:
            recent = conn.execute(
                f"SELECT COUNT(*) FROM memory_nodes "  # noqa: S608 — _CREATED_AT_SEC is a constant
                f"WHERE {_CREATED_AT_SEC} > CAST(strftime('%s','now','-14 days') AS INTEGER)"
            ).fetchone()[0]
            drifted = conn.execute(
                f"SELECT COUNT(*) FROM memory_nodes "  # noqa: S608 — placeholders parameterized
                f"WHERE {_CREATED_AT_SEC} > CAST(strftime('%s','now','-14 days') AS INTEGER) "
                f"  AND (who IS NULL OR who IN ({in_params}))",
                placeholders_list,
            ).fetchone()[0]
    except Exception as exc:  # noqa: BLE001
        return CheckResult(
            name="db.who_attribution",
            category=_CATEGORY,
            status=Status.WARN,
            summary=f"who-attribution probe raised {type(exc).__name__}",
            detail=str(exc),
        )

    if recent == 0:
        return CheckResult(
            name="db.who_attribution",
            category=_CATEGORY,
            status=Status.OK,
            summary="no memories in the last 14 days (nothing to attribute)",
            metadata={"recent_rows": 0, "drifted_rows": 0},
        )
    pct = 100.0 * drifted / recent
    md = {
        "recent_rows": recent,
        "drifted_rows": drifted,
        "drift_pct": round(pct, 2),
        "warn_threshold_pct": _WHO_DRIFT_WARN_PCT,
        "error_threshold_pct": _WHO_DRIFT_ERROR_PCT,
    }
    if pct >= _WHO_DRIFT_ERROR_PCT:
        return CheckResult(
            name="db.who_attribution",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=(
                f"{drifted:,} of {recent:,} recent memories ({pct:.1f}%) have placeholder `who`"
            ),
            fix_hint=(
                "1) Run scripts/ops/canonicalize_who.py --dry-run to plan a backfill. "
                "2) Verify the openclaw plugin's resolveAuthorId is reaching this DB "
                "(restart gateway if the process is older than the latest plugin code)."
            ),
            metadata=md,
        )
    if pct >= _WHO_DRIFT_WARN_PCT:
        return CheckResult(
            name="db.who_attribution",
            category=_CATEGORY,
            status=Status.WARN,
            summary=(
                f"{drifted:,} of {recent:,} recent memories ({pct:.1f}%) have placeholder `who`"
            ),
            fix_hint="Inspect with scripts/ops/canonicalize_who.py --dry-run; backfill if appropriate.",
            metadata=md,
        )
    return CheckResult(
        name="db.who_attribution",
        category=_CATEGORY,
        status=Status.OK,
        summary=(
            f"{recent - drifted:,} of {recent:,} recent memories have canonical `who` "
            f"({100 - pct:.1f}%)"
        ),
        metadata=md,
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
