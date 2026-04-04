"""AC-16: unified_db can be imported even if sqlite_vec/sqlean are missing."""

from __future__ import annotations

import pytest


def test_has_sqlite_vec_flag_exists():
    """unified_db must expose _HAS_SQLITE_VEC as a boolean flag."""
    from nima_core.storage.unified_db import _HAS_SQLITE_VEC

    assert isinstance(_HAS_SQLITE_VEC, bool), (
        f"_HAS_SQLITE_VEC should be bool, got {type(_HAS_SQLITE_VEC)}"
    )


def test_has_sqlean_flag_exists():
    """unified_db must expose _HAS_SQLEAN as a boolean flag."""
    from nima_core.storage.unified_db import _HAS_SQLEAN

    assert isinstance(_HAS_SQLEAN, bool), (
        f"_HAS_SQLEAN should be bool, got {type(_HAS_SQLEAN)}"
    )


def test_unified_db_importable():
    """unified_db module should import without error regardless of extensions."""
    import nima_core.storage.unified_db as udb

    # Core functions should exist
    assert hasattr(udb, "get_unified_conn")
    assert hasattr(udb, "insert_memory_vec")
    assert hasattr(udb, "_HAS_SQLITE_VEC")
    assert hasattr(udb, "_HAS_SQLEAN")


def test_insert_memory_vec_noop_without_sqlite_vec():
    """insert_memory_vec should silently no-op when sqlite_vec is absent."""
    from nima_core.storage.unified_db import _HAS_SQLITE_VEC, insert_memory_vec

    if _HAS_SQLITE_VEC:
        pytest.skip("sqlite_vec IS installed — cannot test fallback no-op")

    # Should not raise even with a fake conn
    class FakeConn:
        def execute(self, *a, **kw):
            raise AssertionError("Should not be called when sqlite_vec is absent")

    insert_memory_vec(FakeConn(), 1, b"fake")  # Should silently return
