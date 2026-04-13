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

_MCP_TEST_DB_DIR = tempfile.mkdtemp(prefix="nima-mcp-tests-")
_MCP_TEST_DB_PATH = os.path.join(_MCP_TEST_DB_DIR, "nima.db")

# Do NOT use setdefault — we specifically want to override any
# NIMA_DB_PATH the shell might have set. Tests must never write
# to the real user DB.
os.environ["NIMA_DB_PATH"] = _MCP_TEST_DB_PATH
os.environ.setdefault("NIMA_REQUIRE_OLLAMA", "0")
