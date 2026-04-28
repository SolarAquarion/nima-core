"""Tests for scripts/ops/backup_nima_db.py and repair_nima_db.py.

Every test operates on a disposable SQLite file under ``tmp_path`` —
no production data is touched.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


def test_backup_script_copies_and_verifies(tmp_path):
    src = tmp_path / "src.db"
    c = sqlite3.connect(str(src))
    try:
        c.execute("CREATE TABLE t(id INTEGER)")
        c.execute("INSERT INTO t(id) VALUES (1)")
        c.commit()
    finally:
        c.close()

    backup_dir = tmp_path / "backups"
    env = {
        **os.environ,
        "NIMA_DB_PATH": str(src),
        "NIMA_BACKUP_DIR": str(backup_dir),
    }
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/ops/backup_nima_db.py")],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, f"stderr={result.stderr}"
    backups = list(backup_dir.glob("nima.db.backup.*"))
    assert len(backups) == 1
    assert backups[0].stat().st_size == src.stat().st_size


def test_backup_script_reports_missing_source(tmp_path):
    env = {
        **os.environ,
        "NIMA_DB_PATH": str(tmp_path / "nope.db"),
        "NIMA_BACKUP_DIR": str(tmp_path / "backups"),
    }
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/ops/backup_nima_db.py")],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 2
    assert "does not exist" in result.stderr


def _make_fixture_db(path: Path) -> None:
    c = sqlite3.connect(str(path))
    try:
        c.execute(
            "CREATE TABLE memory_nodes("
            "id INTEGER PRIMARY KEY, text TEXT, who TEXT, layer TEXT, "
            "summary TEXT, affect_json TEXT, session_key TEXT, "
            "conversation_id TEXT, turn_id TEXT, created_at INTEGER, "
            "embedding BLOB, fe_score REAL, strength REAL, decay_rate REAL, "
            "last_accessed INTEGER, is_ghost INTEGER DEFAULT 0, "
            "dismissal_count INTEGER DEFAULT 0, themes TEXT, "
            "extraction_status TEXT DEFAULT 'pending', timestamp INTEGER, "
            "lobe TEXT, region TEXT, cortex TEXT"
            ")"
        )
        c.execute("INSERT INTO memory_nodes(id, text) VALUES (1, 'hi')")
        c.commit()
    finally:
        c.close()


def test_repair_script_dry_run_does_not_modify(tmp_path):
    src = tmp_path / "src.db"
    _make_fixture_db(src)
    before = src.stat().st_mtime_ns

    env = {**os.environ, "NIMA_DB_PATH": str(src)}
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/ops/repair_nima_db.py"), "--dry-run"],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, f"stderr={result.stderr}"
    assert src.stat().st_mtime_ns == before
    # No .repaired sidecar should exist
    assert not (tmp_path / "src.db.repaired").exists()


def test_repair_script_execute_writes_repaired_copy(tmp_path):
    src = tmp_path / "src.db"
    _make_fixture_db(src)

    env = {**os.environ, "NIMA_DB_PATH": str(src)}
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts/ops/repair_nima_db.py"), "--execute"],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0, f"stderr={result.stderr}\nstdout={result.stdout}"

    repaired = Path(str(src) + ".repaired")
    assert repaired.exists()

    # Row data preserved
    c = sqlite3.connect(str(repaired))
    try:
        rows = c.execute("SELECT id, text FROM memory_nodes").fetchall()
    finally:
        c.close()
    assert rows == [(1, "hi")]
