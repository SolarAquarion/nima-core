"""PR2a unit tests: RRFRetriever.retrieve() requires namespaces.

Fail-closed contract: a caller that forgets to pass `namespaces`
gets a ValueError before any SQL fires. Empty sets, None, and
sets containing empty/non-string elements are all rejected.
"""

from __future__ import annotations

import pytest

from nima_core.cognition.rrf_retriever import (
    RRFRetriever,
    _build_namespace_filter,
)
from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL


def test_build_namespace_filter_single_user() -> None:
    sql, params = _build_namespace_filter({"alice"})
    assert sql == "mn.namespace IN (?)"
    assert params == ["alice"]


def test_build_namespace_filter_multi_namespace_sorted() -> None:
    """Multi-element sets must produce sorted params for deterministic logging."""
    sql, params = _build_namespace_filter({"charlie", "alice", "bob"})
    assert sql == "mn.namespace IN (?,?,?)"
    assert params == ["alice", "bob", "charlie"]


def test_build_namespace_filter_admin_short_circuit() -> None:
    """The admin sentinel collapses the filter to 1=1 with no params."""
    sql, params = _build_namespace_filter({NAMESPACE_ADMIN_ALL})
    assert sql == "1=1"
    assert params == []


def test_build_namespace_filter_admin_with_other_namespaces() -> None:
    """Even when other namespaces are also present, the sentinel wins
    and the filter degrades to no-op. This mirrors the SQL admin
    semantics in §6 of the federation RFC."""
    sql, params = _build_namespace_filter({"alice", NAMESPACE_ADMIN_ALL})
    assert sql == "1=1"
    assert params == []


def test_build_namespace_filter_custom_column() -> None:
    """The column argument lets bare-table queries use `namespace`
    instead of `mn.namespace`."""
    sql, params = _build_namespace_filter({"alice"}, column="namespace")
    assert sql == "namespace IN (?)"
    assert params == ["alice"]


def test_build_namespace_filter_empty_set_raises() -> None:
    with pytest.raises(ValueError, match="namespaces is required"):
        _build_namespace_filter(set())


def test_build_namespace_filter_none_raises() -> None:
    with pytest.raises(ValueError, match="namespaces is required"):
        _build_namespace_filter(None)  # type: ignore[arg-type]


def test_build_namespace_filter_empty_string_element_raises() -> None:
    with pytest.raises(ValueError, match="non-empty strings"):
        _build_namespace_filter({"alice", ""})


def test_build_namespace_filter_whitespace_only_element_raises() -> None:
    with pytest.raises(ValueError, match="non-empty strings"):
        _build_namespace_filter({"alice", "   "})


def test_build_namespace_filter_non_string_element_raises() -> None:
    with pytest.raises(ValueError, match="non-empty strings"):
        _build_namespace_filter({"alice", 42})  # type: ignore[arg-type]


def test_rrf_retrieve_requires_namespaces_kwarg() -> None:
    """RRFRetriever.retrieve() must reject a missing namespaces arg.

    The retriever doesn't actually need a working DB to fail this
    check — the validation runs before any SQL fires.
    """
    retriever = RRFRetriever()
    with pytest.raises(ValueError, match="namespaces is required"):
        retriever.retrieve("any query", namespaces=None)


def test_rrf_retrieve_rejects_empty_namespaces() -> None:
    retriever = RRFRetriever()
    with pytest.raises(ValueError, match="namespaces is required"):
        retriever.retrieve("any query", namespaces=set())


def test_rrf_retrieve_ids_requires_namespaces() -> None:
    """The convenience wrapper inherits the same fail-closed semantics."""
    retriever = RRFRetriever()
    with pytest.raises(ValueError, match="namespaces is required"):
        retriever.retrieve_ids("any query", namespaces=None)
