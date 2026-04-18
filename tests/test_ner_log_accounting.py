"""Regression: NER writers must report entities_added/relations_added to the log.

Prior bug: dream/consolidator.py and scripts/indefinite_ner_backfill.py both
persisted entities and relations correctly but called log_extraction without
passing the added counts. Result: 123 "success" rows in ner_extraction_log with
entities_found > 0 but entities_added = 0, masking real persistence activity
and preventing downstream diagnostics from distinguishing a working pipeline
from a silent no-op.

The consolidator additionally passed link_memory_to_entity without the required
`role` argument, raising TypeError on every call (silently counted as "failed").
"""

from __future__ import annotations

import ast
from pathlib import Path


_REPO_ROOT = Path(__file__).resolve().parents[1]


def _parse(path: Path) -> ast.AST:
    return ast.parse(path.read_text())


def _find_calls(tree: ast.AST, name: str) -> list[ast.Call]:
    out: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == name:
            out.append(node)
        elif isinstance(func, ast.Attribute) and func.attr == name:
            out.append(node)
    return out


def _kwarg_names(call: ast.Call) -> set[str]:
    return {kw.arg for kw in call.keywords if kw.arg}


# Every NER writer entrypoint must pass `entities_added`/`relations_added` to
# log_extraction and `role` to link_memory_to_entity. Adding a new writer
# without updating this list re-opens the original bug class.
_NER_WRITER_SOURCES = (
    ("nima_core", "dream", "consolidator.py"),
    ("scripts", "indefinite_ner_backfill.py"),
    ("scripts", "ner_backfill.py"),
)


import pytest


@pytest.mark.parametrize("source", _NER_WRITER_SOURCES, ids=lambda s: "/".join(s))
def test_log_extraction_reports_counts(source):
    """Every success-path log_extraction call must pass entities_added +
    relations_added. Covers consolidator, indefinite_ner_backfill, and
    ner_backfill so a regression can't hide in one of the three."""
    path = _REPO_ROOT.joinpath(*source)
    tree = _parse(path)
    calls = _find_calls(tree, "log_extraction")
    assert calls, f"expected at least one log_extraction call in {path}"
    for call in calls:
        kwargs = _kwarg_names(call)
        assert "entities_added" in kwargs and "relations_added" in kwargs, (
            f"{path}: log_extraction must pass entities_added + relations_added "
            "so the NER log reflects persistence reality, not zero."
        )


@pytest.mark.parametrize("source", _NER_WRITER_SOURCES, ids=lambda s: "/".join(s))
def test_link_memory_to_entity_passes_role(source):
    """link_memory_to_entity(conn, memory_id, entity_id, role) — role is required.
    Missing it raises TypeError and the whole memory's processing aborts."""
    path = _REPO_ROOT.joinpath(*source)
    tree = _parse(path)
    calls = _find_calls(tree, "link_memory_to_entity")
    if not calls:
        pytest.skip(f"{path} has no link_memory_to_entity call")
    for call in calls:
        passes_role_positional = len(call.args) >= 4
        passes_role_kwarg = "role" in _kwarg_names(call)
        assert passes_role_positional or passes_role_kwarg, (
            f"{path}: link_memory_to_entity must receive `role`; "
            "missing it raises TypeError at call time."
        )


def test_link_memory_to_entity_signature_still_requires_role():
    """Belt-and-suspenders: guard against signature drift."""
    import inspect

    from nima_core.storage.unified_db import link_memory_to_entity

    sig = inspect.signature(link_memory_to_entity)
    required = [
        n for n, p in sig.parameters.items()
        if p.default is inspect.Parameter.empty
    ]
    assert "role" in required, (
        f"link_memory_to_entity signature changed: required params are {required}. "
        f"Update callers in consolidator.py and indefinite_ner_backfill.py."
    )
