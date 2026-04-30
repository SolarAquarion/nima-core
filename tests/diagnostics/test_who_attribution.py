"""Coverage for db.who_attribution + the canonicalization plan builder."""
from __future__ import annotations

import importlib
import sqlite3
import sys
from pathlib import Path

import pytest

from nima_core.diagnostics.types import Status


@pytest.fixture
def fresh_db_with_memories(tmp_path, monkeypatch):
    """Tmp nima.db seeded with rows that exercise the who-attribution check."""
    monkeypatch.setenv("NIMA_HOME", str(tmp_path))
    (tmp_path / "memory").mkdir(parents=True, exist_ok=True)
    (tmp_path / "locks").mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "memory" / "nima.db"

    monkeypatch.setattr("nima_core.config.NIMA_HOME", tmp_path, raising=False)
    monkeypatch.setattr("nima_core.config.NIMA_DB_PATH", db_path, raising=False)
    from nima_core.diagnostics import db_checks
    monkeypatch.setattr(db_checks, "NIMA_DB_PATH", db_path, raising=False)

    from nima_core.storage.open import open_nima_db
    with open_nima_db(db_path) as conn:
        conn.execute("SELECT 1").fetchone()
    return db_path


def _seed(db_path, rows):
    """rows: list of (created_at_offset_seconds, who) tuples."""
    conn = sqlite3.connect(str(db_path))
    cur = conn.cursor()
    for offset, who in rows:
        cur.execute(
            "INSERT INTO memory_nodes (created_at, who, text, layer, namespace) "
            "VALUES (strftime('%s','now') + ?, ?, 'test', 'output', 'lilu')",
            (offset, who),
        )
    conn.commit()
    conn.close()


def test_who_attribution_ok_when_all_canonical(fresh_db_with_memories):
    _seed(fresh_db_with_memories, [
        (-3600, "lilu"), (-3600, "david"), (-3600, "korben"), (-3600, "claude-code"),
    ])
    from nima_core.diagnostics.db_checks import _db_who_attribution
    result = _db_who_attribution()
    assert result.status is Status.OK
    assert result.metadata["drifted_rows"] == 0
    assert result.metadata["drift_pct"] == 0.0


def test_who_attribution_warn_at_low_drift(fresh_db_with_memories):
    # 1 of 14 = 7.1% — between 5% (warn) and 20% (error)
    _seed(fresh_db_with_memories, [(-3600, "lilu")] * 13 + [(-3600, "self")])
    from nima_core.diagnostics.db_checks import _db_who_attribution
    result = _db_who_attribution()
    assert result.status is Status.WARN
    assert result.metadata["drift_pct"] >= 5.0
    assert result.metadata["drift_pct"] < 20.0


def test_who_attribution_error_at_high_drift(fresh_db_with_memories):
    # 5 of 10 = 50% > 20% error threshold
    _seed(fresh_db_with_memories, [(-3600, "lilu")] * 5 + [(-3600, "self")] * 5)
    from nima_core.diagnostics.db_checks import _db_who_attribution
    result = _db_who_attribution()
    assert result.status is Status.ERROR
    assert result.metadata["drift_pct"] >= 20.0


def test_who_attribution_ignores_old_rows(fresh_db_with_memories):
    """30+ days old rows shouldn't count toward the drift fraction."""
    one_year = 365 * 86400
    _seed(fresh_db_with_memories, [
        (-3600, "lilu"),                # recent, canonical
        (-one_year, "self"),             # ancient, drifted — shouldn't count
        (-one_year, "self"),
    ])
    from nima_core.diagnostics.db_checks import _db_who_attribution
    result = _db_who_attribution()
    assert result.status is Status.OK
    assert result.metadata["recent_rows"] == 1
    assert result.metadata["drifted_rows"] == 0


def test_who_attribution_skip_on_empty_db(fresh_db_with_memories):
    from nima_core.diagnostics.db_checks import _db_who_attribution
    result = _db_who_attribution()
    assert result.status is Status.OK
    assert "nothing to attribute" in result.summary.lower()


def test_who_attribution_treats_empty_string_as_drift(fresh_db_with_memories):
    """Federated rows with `who=''` should count as drifted, not canonical."""
    _seed(fresh_db_with_memories, [
        (-3600, "lilu"), (-3600, "lilu"),
        (-3600, ""), (-3600, ""), (-3600, ""),  # 60% drift
    ])
    from nima_core.diagnostics.db_checks import _db_who_attribution
    result = _db_who_attribution()
    assert result.status is Status.ERROR
    assert result.metadata["drifted_rows"] == 3


# ---------------------------------------------------------------------------
# canonicalize_who.py — exercised via --dry-run subprocess so the script's
# real argparse + env-resolution path is what gets covered, not a synthetic
# direct-import path that has fragile fixture interactions.
# ---------------------------------------------------------------------------

def test_canonicalize_subagent_rule_catches_legacy_bot_id(fresh_db_with_memories):
    """Subagent rule must rewrite who=<parent-bot> rows under agent:<slot>: keys.

    Pre-fix code stamped subagent assistant turns with cfg.agentId
    instead of the slot, so a `agent:korben:...` session could land
    with who="lilu". The backfill needs to repair those, not just the
    generic "self"/"assistant" placeholders.
    """
    conn = sqlite3.connect(str(fresh_db_with_memories))
    cur = conn.cursor()
    # Three legacy shapes, all under a korben subagent session_key:
    #   1. who="lilu" (parent bot leaking through) — must rewrite
    #   2. who="self" (generic placeholder) — must rewrite
    #   3. who=NULL — must rewrite
    # And one parent-namespace row that must NOT be touched.
    cur.executemany(
        "INSERT INTO memory_nodes (created_at, who, text, layer, namespace, session_key) "
        "VALUES (strftime('%s','now'), ?, 'x', ?, 'lilu', ?)",
        [
            ("lilu",  "output", "agent:korben:s1"),
            ("self",  "output", "agent:korben:s2"),
            (None,    "output", "agent:korben:s3"),
            ("lilu",  "output", "default:s1"),  # not a subagent, leave alone
        ],
    )
    conn.commit()
    conn.close()

    # Import the plan builder directly. The script lives outside the
    # package tree, so we load by file path. We must also register the
    # module under its name in sys.modules BEFORE exec_module, because
    # the script uses @dataclass — and Python's dataclass machinery
    # walks sys.modules to resolve forward-reference annotations on
    # class fields. Without the registration, dataclass() crashes with
    # AttributeError on `sys.modules.get(cls.__module__).__dict__`.
    import importlib.util
    repo = Path(__file__).resolve().parent.parent.parent
    spec = importlib.util.spec_from_file_location(
        "_canonicalize_who",
        repo / "scripts" / "ops" / "canonicalize_who.py",
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_canonicalize_who"] = mod
    try:
        spec.loader.exec_module(mod)
        conn = sqlite3.connect(str(fresh_db_with_memories))
        plans = mod.build_plan(conn, bot="lilu", human="david")
        conn.close()
    finally:
        sys.modules.pop("_canonicalize_who", None)

    # The slot:korben plan should account for the 3 subagent rows
    # (who="lilu", who="self", who=NULL). The 4th row stays put.
    korben_plans = [p for p in plans if "slot:korben" in p.label]
    assert korben_plans, f"expected slot:korben plan, got {[p.label for p in plans]}"
    assert korben_plans[0].rows == 3, (
        f"expected 3 subagent rows to rewrite (incl. the legacy "
        f"who=lilu case), got {korben_plans[0].rows}"
    )


def test_canonicalize_dry_run_smoke(fresh_db_with_memories, monkeypatch):
    """`canonicalize_who.py --dry-run` returns 0 against a seeded DB."""
    import os
    import subprocess
    conn = sqlite3.connect(str(fresh_db_with_memories))
    cur = conn.cursor()
    for who in ("self", "user", "lilu"):
        cur.execute(
            "INSERT INTO memory_nodes (created_at, who, text, layer, namespace) "
            "VALUES (strftime('%s','now'), ?, 'x', 'output', 'lilu')",
            (who,),
        )
    conn.commit()
    conn.close()

    repo = Path(__file__).resolve().parent.parent.parent
    script = repo / "scripts" / "ops" / "canonicalize_who.py"
    py = repo / "venv" / "bin" / "python3"
    if not py.exists():
        py = Path(sys.executable)

    # Inherit the test runner's environment (VIRTUAL_ENV, PYTHONPATH,
    # locale, etc.) so the subprocess can resolve nima_core the same way
    # the rest of the test suite does. Override only the variables the
    # script's behavior depends on.
    env = os.environ.copy()
    env.update({
        "NIMA_HOME": str(fresh_db_with_memories.parent.parent),
    })
    proc = subprocess.run(
        [str(py), str(script), "--dry-run", "--bot", "lilu", "--human", "david"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}\nstdout: {proc.stdout}"
    # Output should mention the plan and exit cleanly.
    assert "DRY-RUN" in proc.stdout
    assert "Plan" in proc.stdout
