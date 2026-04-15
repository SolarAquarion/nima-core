"""Shared pytest configuration for tests/mcp/.

This file runs BEFORE any test module in tests/mcp/ is imported,
which matters because `nima_core.config` resolves paths from env
vars at import time and caches the result as a module constant.
If a test module sets NIMA_DB_PATH after `nima_core.config` has
already been imported by an earlier test, the override is a
no-op and the test ends up writing to the real production DB.

We force a dedicated temp SQLite path and a safe default for
NIMA_REQUIRE_OLLAMA here, where both take effect before any
nima_core imports happen.
"""

from __future__ import annotations

import os
import tempfile
import weakref

import pytest

_MCP_TEST_DB_DIR = tempfile.mkdtemp(prefix="nima-mcp-tests-")
_MCP_TEST_DB_PATH = os.path.join(_MCP_TEST_DB_DIR, "nima.db")

# Do NOT use setdefault — we specifically want to override any
# NIMA_DB_PATH the shell might have set. Tests must never write
# to the real user DB.
os.environ["NIMA_DB_PATH"] = _MCP_TEST_DB_PATH
os.environ.setdefault("NIMA_REQUIRE_OLLAMA", "0")


# Track every RRFRetriever instance created during a test so we can
# close their persistent thread pools before the test's tmp_path
# fixture unlinks the DB file. Without this, keyword FTS5 orphan
# threads from one test can still be running against a now-deleted
# DB file when the next test starts, which segfaults sqlite.
_retriever_instances: "weakref.WeakSet" = weakref.WeakSet()


@pytest.fixture(autouse=True)
def _close_retrievers_after_test():
    """Close every RRFRetriever created during the test.

    Autouse so every test in tests/mcp/ gets the cleanup whether or
    not it creates a retriever directly. The weak set drops any
    instance already collected by the time we iterate.
    """
    from nima_core.cognition.rrf_retriever import RRFRetriever

    _orig_init = RRFRetriever.__init__

    def _tracking_init(self, *args, **kwargs):
        _orig_init(self, *args, **kwargs)
        _retriever_instances.add(self)

    RRFRetriever.__init__ = _tracking_init  # type: ignore[method-assign]
    try:
        yield
    finally:
        RRFRetriever.__init__ = _orig_init  # type: ignore[method-assign]
        for r in list(_retriever_instances):
            try:
                r.close(wait=True)
            except Exception:
                pass
        _retriever_instances.clear()
