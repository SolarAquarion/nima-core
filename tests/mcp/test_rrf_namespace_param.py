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
from unittest.mock import patch

import pytest

from nima_core.cognition.keyword_retriever import KeywordRetriever
from nima_core.cognition.graph_retriever import GraphRetriever


class FakeCursor:
    """Captures every conn.execute(sql, params) call.

    Pass ``first_rows`` to have the first fetchall() return those rows
    instead of [].  This is used by keyword-retriever tests to return
    fake FTS5 rowids so the two-step retriever reaches the post-filter
    step.  Graph-retriever tests leave ``first_rows`` as [] (default).
    """

    def __init__(self, first_rows: List[Any] | None = None) -> None:
        self.calls: List[Tuple[str, List[Any]]] = []
        self._call_count: int = 0
        self._first_rows: List[Any] = first_rows if first_rows is not None else []

    def execute(self, sql: str, params: Any = None) -> "FakeCursor":
        self.calls.append((sql, list(params) if params is not None else []))
        self._call_count += 1
        return self

    def fetchall(self) -> List[Any]:
        if self._call_count == 1 and self._first_rows:
            return self._first_rows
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
    """KeywordRetriever.retrieve must apply a namespace IN filter in the
    post-filter step (Step 2) of the two-step BM25 retrieval."""
    # Point retriever at a fake path that won't exist; we'll
    # monkeypatch sqlite3.connect to return our FakeCursor.
    fake_db = tmp_path / "fake.db"
    fake_db.touch()  # so KeywordRetriever.__init__ marks it available
    retriever = KeywordRetriever(db_path=fake_db)

    # Provide fake FTS5 rowids so the two-step retriever reaches Step 2.
    captured_cursor = FakeCursor(first_rows=[(1, -1.0), (2, -2.0)])

    def fake_connect(path: str, timeout: float = 0, readonly: bool = False) -> FakeCursor:  # noqa: ARG001
        return captured_cursor

    with patch("nima_core.cognition.keyword_retriever.open_nima_db", side_effect=fake_connect):
        retriever.retrieve("test query", top_k=20, namespaces={"alice", "bob"})

    # Two SQL calls expected: Step 1 = bare FTS5 MATCH, Step 2 = namespace post-filter
    assert len(captured_cursor.calls) == 2, (
        f"expected exactly two SQL calls (FTS5 + post-filter), got {len(captured_cursor.calls)}: "
        f"{[c[0][:60] for c in captured_cursor.calls]}"
    )

    # Step 1: bare FTS5 query — no JOIN, just MATCH
    # _preprocess_fts_query transforms "test query" → "test OR query"
    # (stop-word stripping + OR join), so we check for OR-joined terms.
    fts_sql, fts_params = captured_cursor.calls[0]
    assert "memory_fts MATCH" in fts_sql, f"Step 1 must be an FTS5 MATCH query: {fts_sql}"
    assert "test" in fts_params[0] and "query" in fts_params[0], (
        f"Step 1 first param must contain the query terms: {fts_params}"
    )

    # Step 2: post-filter on memory_nodes with namespace clause
    post_sql, post_params = captured_cursor.calls[1]
    assert "memory_nodes" in post_sql, f"Step 2 must reference memory_nodes: {post_sql}"
    assert "mn.namespace IN (?,?)" in post_sql, f"Step 2 must contain namespace clause: {post_sql}"
    # Namespace params are sorted alphabetically: alice, bob
    assert "alice" in post_params, f"alice must be in Step 2 params: {post_params}"
    assert "bob" in post_params, f"bob must be in Step 2 params: {post_params}"


def test_keyword_retrieve_with_scores_sql_contains_namespace_filter(tmp_path) -> None:
    fake_db = tmp_path / "fake.db"
    fake_db.touch()
    retriever = KeywordRetriever(db_path=fake_db)

    # Provide fake FTS5 rowids so retrieve_with_scores reaches the
    # post-filter step (two-step approach — no JOIN in step 1).
    captured_cursor = FakeCursor(first_rows=[(1, -1.0), (2, -2.0)])

    def fake_connect(path: str, timeout: float = 0, readonly: bool = False) -> FakeCursor:  # noqa: ARG001
        return captured_cursor

    with patch("nima_core.cognition.keyword_retriever.open_nima_db", side_effect=fake_connect):
        retriever.retrieve_with_scores("scores query", top_k=10, namespaces={"lilu"})

    # Two calls: Step 1 = FTS5 MATCH, Step 2 = namespace post-filter on memory_nodes
    assert len(captured_cursor.calls) == 2, (
        f"expected 2 SQL calls (FTS5 + post-filter), got {len(captured_cursor.calls)}: "
        f"{[c[0][:60] for c in captured_cursor.calls]}"
    )

    # Step 1: bare FTS5 query
    fts_sql, fts_params = captured_cursor.calls[0]
    assert "memory_fts MATCH" in fts_sql, f"Step 1 must be FTS5 MATCH: {fts_sql}"
    # _preprocess_fts_query transforms "scores query" → OR-joined terms
    assert "scores" in fts_params[0] or "query" in fts_params[0], (
        f"Step 1 param must contain query terms: {fts_params}"
    )

    # Step 2: post-filter on memory_nodes with namespace clause
    post_sql, post_params = captured_cursor.calls[1]
    assert "memory_nodes mn" in post_sql, f"Step 2 must reference memory_nodes: {post_sql}"
    assert "mn.namespace IN (?)" in post_sql, f"Step 2 must contain namespace clause: {post_sql}"
    assert "lilu" in post_params, f"lilu must be in Step 2 params: {post_params}"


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
