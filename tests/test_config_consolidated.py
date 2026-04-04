"""AC-7: No direct os.environ reads outside config.py in nima_core/."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

# Files that are allowed to read os.environ directly
_ALLOWED_FILES = {
    "config.py",
}

# Known exceptions: API key reads in specific modules (documented)
_ALLOWED_EXCEPTIONS = {
    "darwinism.py",      # DARWIN_LLM_API_KEY / OLLAMA_API_KEY
    "llm_client.py",     # dotenv-style key injection
    "reranker.py",       # DEEPINFRA_API_KEY
    "graph_repository.py",  # NIMA_HOME / NIMA_DB_PATH (legacy, from main)
    "registry.py",          # NIMA_GATEWAY_ID (federation module, from main)
}


def test_no_direct_environ_outside_config():
    """Only config.py and documented exceptions should read os.environ/os.getenv."""
    nima_core_dir = Path(__file__).resolve().parent.parent / "nima_core"
    assert nima_core_dir.is_dir()

    pattern = re.compile(r"os\.environ|os\.getenv")
    violations = []

    for py_file in nima_core_dir.rglob("*.py"):
        rel = py_file.relative_to(nima_core_dir)
        filename = rel.name

        if filename in _ALLOWED_FILES or filename in _ALLOWED_EXCEPTIONS:
            continue

        content = py_file.read_text(errors="ignore")
        for i, line in enumerate(content.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            if pattern.search(line):
                violations.append(f"{rel}:{i}: {stripped[:120]}")

    assert len(violations) == 0, (
        f"Found {len(violations)} os.environ/os.getenv reads outside config.py:\n"
        + "\n".join(violations[:20])
    )
