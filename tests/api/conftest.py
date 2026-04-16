"""Shared pytest configuration for tests/api/.

Mirrors tests/mcp/conftest.py: ``nima_core.config`` resolves
``NIMA_DB_PATH`` from the environment exactly once at import time
and caches the result as a module constant. We must override the
env var BEFORE any nima_core module is imported so the API layer
points at a tmp DB instead of the real user database.
"""

from __future__ import annotations

import os
import tempfile

_API_TEST_DB_DIR = tempfile.mkdtemp(prefix="nima-api-tests-")
_API_TEST_DB_PATH = os.path.join(_API_TEST_DB_DIR, "nima.db")

os.environ["NIMA_DB_PATH"] = _API_TEST_DB_PATH
os.environ.setdefault("NIMA_REQUIRE_OLLAMA", "0")


def _warm_schema() -> None:
    """Force schema initialization on the tmp DB before any test runs.

    The API server has two connection helpers: ``get_unified_conn``
    (which loads sqlite-vec AND creates tables) and
    ``_create_nima_conn`` (which does neither). In production the
    first request usually hits ``/retrieve`` which goes through
    ``get_unified_conn`` and incidentally warms the schema; the
    smoke tests can hit any endpoint first, so cold ``/memorize``
    or ``/delete`` calls used to trip on ``no such table:
    memory_nodes``. Calling ``get_unified_conn`` once here makes
    test ordering irrelevant. The cleanup passes that follow this
    one will collapse the two helpers — at which point this
    warm-up becomes redundant and can be removed.
    """
    from nima_core.storage.unified_db import get_unified_conn

    conn = get_unified_conn(_API_TEST_DB_PATH)
    conn.close()


_warm_schema()
