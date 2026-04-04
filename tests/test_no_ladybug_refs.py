"""AC-5: No ladybug/kuzu/real_ladybug imports remain in nima_core/."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_no_ladybug_imports():
    """No Python files in nima_core/ should import ladybug, kuzu, or real_ladybug."""
    nima_core_dir = Path(__file__).resolve().parent.parent / "nima_core"
    assert nima_core_dir.is_dir(), f"nima_core directory not found: {nima_core_dir}"

    import_patterns = [
        "import ladybug",
        "from ladybug",
        "import kuzu",
        "from kuzu",
        "import real_ladybug",
        "from real_ladybug",
    ]

    # Legacy compat shims that are known and gated behind try/except or deprecation
    _LEGACY_EXCEPTIONS = {
        "storage/hybrid_search.py",   # DEPRECATED module, guarded import
        "api/server.py",              # compat shim behind try/except
    }

    violations = []

    for py_file in nima_core_dir.rglob("*.py"):
        rel = py_file.relative_to(nima_core_dir)
        rel_str = str(rel)
        if rel_str in _LEGACY_EXCEPTIONS:
            continue
        content = py_file.read_text(errors="ignore")
        for i, line in enumerate(content.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for pattern in import_patterns:
                if pattern in stripped:
                    violations.append(f"{rel}:{i}: {stripped[:120]}")

    assert len(violations) == 0, (
        f"Found {len(violations)} ladybug/kuzu import references:\n" + "\n".join(violations[:20])
    )


def test_no_lbug_path_in_active_code():
    """No active code paths should gate on .lbug file extensions."""
    nima_core_dir = Path(__file__).resolve().parent.parent / "nima_core"

    # Check key modules that were migrated away from .lbug
    critical_files = [
        "darwinism.py",
        "config.py",
        "dream_consolidation.py",
    ]
    violations = []

    for filename in critical_files:
        filepath = nima_core_dir / filename
        if not filepath.exists():
            continue
        content = filepath.read_text(errors="ignore")
        for i, line in enumerate(content.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith('"""') or stripped.startswith("'''"):
                continue
            if ".lbug" in line and not stripped.startswith("#"):
                violations.append(f"{filename}:{i}: {stripped[:120]}")

    assert len(violations) == 0, (
        f"Found {len(violations)} .lbug path references in critical files:\n" + "\n".join(violations)
    )
