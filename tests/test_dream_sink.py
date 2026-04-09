"""Architectural lint: Dream subsystem must remain a pure sink.

No module outside nima_core/dream/ should import from nima_core.dream.
This preserves the unidirectional data flow where dream consumes from
other subsystems but never feeds back into them.
"""

import ast
import os
from pathlib import Path

# Anchor to repo root regardless of working directory
_REPO_ROOT = Path(__file__).resolve().parent.parent
_NIMA_CORE = _REPO_ROOT / "nima_core"

# Known re-export shims that legitimately import from dream
ALLOWLIST = {
    str(_NIMA_CORE / "dream_consolidation.py"),
}


def test_no_external_imports_from_dream():
    """No module outside nima_core/dream/ should import from nima_core.dream."""
    violations = []
    dream_dir = _NIMA_CORE / "dream"

    for root, _, files in os.walk(_NIMA_CORE):
        root_path = Path(root)
        # Skip dream's own files
        try:
            root_path.relative_to(dream_dir)
            continue
        except ValueError:
            pass

        for f in files:
            if not f.endswith(".py"):
                continue
            path = root_path / f
            if str(path) in ALLOWLIST:
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    if node.module == "nima_core.dream" or node.module.startswith(
                        "nima_core.dream."
                    ):
                        violations.append(f"{path}: imports {node.module}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "nima_core.dream" or alias.name.startswith(
                            "nima_core.dream."
                        ):
                            violations.append(f"{path}: imports {alias.name}")

    assert not violations, "Dream sink violated:\n" + "\n".join(violations)
