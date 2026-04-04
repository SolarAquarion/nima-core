"""AC-8: Darwinism runs on .db paths (no .lbug gate)."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_darwinism_no_lbug_gate():
    """consolidator/darwinism.py must not contain .lbug path gates."""
    darwinism_path = Path(__file__).resolve().parent.parent / "nima_core" / "darwinism.py"
    assert darwinism_path.exists(), f"darwinism.py not found: {darwinism_path}"

    source = darwinism_path.read_text()
    assert ".lbug" not in source, "darwinism.py still contains .lbug reference"


def test_darwinian_engine_accepts_db_path():
    """DarwinianEngine should accept a .db path without error."""
    from nima_core.darwinism import DarwinianEngine

    import os
    import tempfile

    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        # Should not raise for a .db path
        engine = DarwinianEngine(db_path=tmp_path)
        assert engine is not None
    finally:
        Path(tmp_path).unlink(missing_ok=True)
