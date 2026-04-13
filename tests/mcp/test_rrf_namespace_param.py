"""PR2a unit tests: each SQL-issuing retriever must propagate the
namespace filter into its own SQL statement.

We mock the conn.execute call site of each retriever, capture the
SQL string that would have been sent, and assert it contains a
`namespace IN (?, ...)` clause with the correct parameter count
and order. This catches regressions where a future refactor drops
the filter from one signal without anyone noticing.

These tests are pure unit tests — they do not open a real SQLite
connection, do not embed anything, and do not require ollama.
"""

from __future__ import annotations

from typing import Any, List, Tuple
from unittest.mock import MagicMock, patch

import pytest

from nima_core.cognition.keyword_retriever import KeywordRetriever
from nima_core.cognition.graph_retriever import GraphRetriever


class FakeCursor:
    """Captures every conn.execute(sql, params) call."""

    def __init__(self) -> None:
        self.calls: List[Tuple[str, List[Any]]] = []

    def execute(self, sql: str, params: Any = None) -> "FakeCursor":
        self.calls.append((sql, list(params) if params is not None else []))
        # Return self so fetchall() is chainable.
        return self

    def fetchall(self) -> List[Any]:
        return []

    def close(self) -> None:
        pass

    def cursor(self) -> "FakeCursor":
        return self

    def __enter__(self) -> "FakeCursor":
        return self

    def __exit__(self, *exc: Any) -> None:
        pass


# ─── KeywordRetriever ─────────────────────────────────────────────────────────


def test_keyword_retrieve_sql_contains_namespace_filter(tmp_path) -> None:
    """KeywordRetriever.retrieve must JOIN memory_nodes and add the
    namespace IN clause to the BM25 SQL."""
    # Point retriever at a fake path that won't exist; we'll
    # monkeypatch sqlite3.connect to return our FakeCursor.
    fake_db = tmp_path / "fake.db"
    fake_db.touch()  # so KeywordRetriever.__init__ marks it available
    retriever = KeywordRetriever(db_path=fake_db)

    captured_cursor = FakeCursor()

    def fake_connect(path: str, timeout: float = 0) -> FakeCursor:  # noqa: ARG001
        return captured_cursor

    with patch("sqlite3.connect", side_effect=fake_connect):
        retriever.retrieve("test query", top_k=20, namespaces={"alice", "bob"})

    assert len(captured_cursor.calls) == 1, "expected exactly one SQL call"
    sql, params = captured_cursor.calls[0]
    assert "JOIN   memory_nodes mn" in sql, f"must JOIN memory_nodes: {sql}"
    assert "mn.namespace IN (?,?)" in sql, f"must contain namespace clause: {sql}"
    # Params: [query, alice, bob, top_k] — sorted alphabetically
    assert params == ["test query", "alice", "bob", 20]


def test_keyword_retrieve_with_scores_sql_contains_namespace_filter(tmp_path) -> None:
    fake_db = tmp_path / "fake.db"
    fake_db.touch()
    retriever = KeywordRetriever(db_path=fake_db)

    captured_cursor = FakeCursor()

    def fake_connect(path: str, timeout: float = 0) -> FakeCursor:  # noqa: ARG001
        return captured_cursor

    with patch("sqlite3.connect", side_effect=fake_connect):
        retriever.retrieve_with_scores("scores query", top_k=10, namespaces={"lilu"})

    sql, params = captured_cursor.calls[0]
    assert "JOIN   memory_nodes mn" in sql
    assert "mn.namespace IN (?)" in sql
    assert params == ["scores query", "lilu", 10]


def test_keyword_retrieve_rejects_missing_namespaces(tmp_path) -> None:
    fake_db = tmp_path / "fake.db"
    fake_db.touch()
    retriever = KeywordRetriever(db_path=fake_db)
    with pytest.raises(ValueError, match="namespaces is required"):
        retriever.retrieve("q", top_k=10, namespaces=None)


def test_keyword_retrieve_with_scores_rejects_missing_namespaces(tmp_path) -> None:
    fake_db = tmp_path / "fake.db"
    fake_db.touch()
    retriever = KeywordRetriever(db_path=fake_db)
    with pytest.raises(ValueError, match="namespaces is required"):
        retriever.retrieve_with_scores("q", top_k=10, namespaces=None)


# ─── GraphRetriever ───────────────────────────────────────────────────────────


def test_graph_direct_neighbours_sql_filters_both_endpoints() -> None:
    """_get_direct_neighbours must JOIN memory_nodes twice (once for
    each hebbian endpoint) and add a BOTH-endpoint namespace filter."""
    retriever = GraphRetriever.__new__(GraphRetriever)
    retriever._db_path = "/tmp/fake-graph.db"
    retriever._available = True

    captured_cursor = FakeCursor()
    neighbours = retriever._get_direct_neighbours(
        captured_cursor,
        node_ids=[10, 20],
        namespaces={"alice"},
    )

    assert neighbours == {}  # FakeCursor returns nothing
    assert len(captured_cursor.calls) == 1
    sql, params = captured_cursor.calls[0]

    # Both endpoints joined
    assert "JOIN   memory_nodes na ON na.id = he.node_a" in sql
    assert "JOIN   memory_nodes nb ON nb.id = he.node_b" in sql
    # BOTH-endpoint namespace filter — stricter than "either"
    assert "na.namespace IN (?)" in sql
    assert "nb.namespace IN (?)" in sql
    # AND between the two namespace clauses
    assert "na.namespace IN (?) AND nb.namespace IN (?)" in sql
    # Params: ['alice', 'alice', 10, 20, 10, 20] — ns params first,
    # then seed ids twice (node_a IN (...) OR node_b IN (...))
    assert params == ["alice", "alice", 10, 20, 10, 20]


def test_graph_direct_neighbours_admin_skips_filter() -> None:
    """Admin sentinel must collapse the namespace clause to 1=1 on BOTH endpoints."""
    from nima_core.mcp_server.namespace_resolver import NAMESPACE_ADMIN_ALL

    retriever = GraphRetriever.__new__(GraphRetriever)
    retriever._db_path = "/tmp/fake.db"
    retriever._available = True

    captured_cursor = FakeCursor()
    retriever._get_direct_neighbours(
        captured_cursor,
        node_ids=[1, 2],
        namespaces={NAMESPACE_ADMIN_ALL},
    )

    sql, params = captured_cursor.calls[0]
    assert "1=1" in sql
    # No ns_params — only the two seed lists remain
    assert params == [1, 2, 1, 2]


def test_graph_retrieve_rejects_missing_namespaces() -> None:
    retriever = GraphRetriever.__new__(GraphRetriever)
    retriever._db_path = "/tmp/fake.db"
    retriever._available = True
    with pytest.raises(ValueError, match="namespaces is required"):
        retriever.retrieve(seed_ids=[1, 2], namespaces=None)


def test_graph_retrieve_with_scores_rejects_missing_namespaces() -> None:
    retriever = GraphRetriever.__new__(GraphRetriever)
    retriever._db_path = "/tmp/fake.db"
    retriever._available = True
    with pytest.raises(ValueError, match="namespaces is required"):
        retriever.retrieve_with_scores(seed_ids=[1, 2], namespaces=None)
