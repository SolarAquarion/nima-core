"""Tests for RRFRetriever signal degradation under DB health flags."""

from __future__ import annotations

import pytest

from nima_core.cognition.rrf_retriever import RRFRetriever
from nima_core.storage.db_health import (
    DBHealthStatus,
    set_db_health,
    reset_health_for_tests,
    mark_db_corrupt,
)


def test_corrupt_health_skips_keyword(tmp_path):
    reset_health_for_tests()
    r = RRFRetriever(graph_db=tmp_path / "fake.db", parallel=True)
    try:
        mark_db_corrupt(str(r._db_path), reason="test")
        enabled = r._filter_enabled_signals(
            {"vector", "keyword", "graph", "hebbian"}
        )
        assert "keyword" not in enabled
    finally:
        r.close()


def test_ok_health_keeps_all_signals(tmp_path):
    reset_health_for_tests()
    r = RRFRetriever(graph_db=tmp_path / "fake.db", parallel=True)
    try:
        set_db_health(str(r._db_path), DBHealthStatus.OK)
        enabled = r._filter_enabled_signals({"vector", "keyword", "graph"})
        assert enabled == {"vector", "keyword", "graph"}
    finally:
        r.close()


def test_unknown_health_keeps_all_signals(tmp_path):
    """UNKNOWN means no integrity check yet - keep everything until we know."""
    reset_health_for_tests()
    r = RRFRetriever(graph_db=tmp_path / "fake.db", parallel=True)
    try:
        enabled = r._filter_enabled_signals({"vector", "keyword", "graph"})
        assert enabled == {"vector", "keyword", "graph"}
    finally:
        r.close()


def test_corrupt_health_keeps_vector_graph_hebbian(tmp_path):
    reset_health_for_tests()
    r = RRFRetriever(graph_db=tmp_path / "fake.db", parallel=True)
    try:
        mark_db_corrupt(str(r._db_path), reason="test")
        enabled = r._filter_enabled_signals(
            {"vector", "keyword", "graph", "hebbian", "response_patterns", "emotional"}
        )
        assert enabled == {
            "vector", "graph", "hebbian", "response_patterns", "emotional",
        }
    finally:
        r.close()
