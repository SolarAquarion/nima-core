"""AC-14: HiveBus and redis references are gone."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_no_hivebus_references():
    """No Python files in nima_core/ should reference HiveBus."""
    nima_core_dir = Path(__file__).resolve().parent.parent / "nima_core"
    assert nima_core_dir.is_dir()

    violations = []
    for py_file in nima_core_dir.rglob("*.py"):
        content = py_file.read_text(errors="ignore")
        for i, line in enumerate(content.splitlines(), 1):
            if "HiveBus" in line:
                violations.append(
                    f"{py_file.relative_to(nima_core_dir.parent)}:{i}: {line.strip()[:120]}"
                )

    assert len(violations) == 0, (
        f"Found {len(violations)} HiveBus references:\n" + "\n".join(violations)
    )


def test_no_redis_references():
    """No Python files in nima_core/ should import redis."""
    nima_core_dir = Path(__file__).resolve().parent.parent / "nima_core"

    violations = []
    for py_file in nima_core_dir.rglob("*.py"):
        content = py_file.read_text(errors="ignore")
        for i, line in enumerate(content.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            # Check for redis imports (not just the word "redis" in strings)
            if "import redis" in line or "from redis" in line:
                violations.append(
                    f"{py_file.relative_to(nima_core_dir.parent)}:{i}: {stripped[:120]}"
                )

    assert len(violations) == 0, (
        f"Found {len(violations)} redis import references:\n" + "\n".join(violations)
    )


def test_hivemind_still_importable():
    """HiveMind class should still be importable (it exists without HiveBus)."""
    from nima_core.hive_mind import HiveMind

    assert HiveMind is not None
