"""AC-3: KeywordRetriever queries memory_fts, not chunks_fts."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_keyword_retriever_uses_memory_fts():
    """The keyword_retriever module must reference memory_fts, not chunks_fts."""
    source_path = Path(__file__).resolve().parent.parent / "nima_core" / "cognition" / "keyword_retriever.py"
    assert source_path.exists(), f"Source file not found: {source_path}"

    source = source_path.read_text()

    # Must reference memory_fts
    assert "memory_fts" in source, "keyword_retriever.py does not reference memory_fts"

    # Must NOT reference chunks_fts
    assert "chunks_fts" not in source, "keyword_retriever.py still references chunks_fts"


def test_keyword_retriever_fts_query():
    """KeywordRetriever SQL queries should target memory_fts table."""
    source_path = Path(__file__).resolve().parent.parent / "nima_core" / "cognition" / "keyword_retriever.py"
    source = source_path.read_text()

    # Check for actual SQL query patterns against memory_fts
    assert "FROM   memory_fts" in source or "FROM memory_fts" in source, (
        "No SQL query targeting memory_fts found in keyword_retriever.py"
    )
