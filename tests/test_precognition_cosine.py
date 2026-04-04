"""AC-13: Precognition retrieval uses cosine similarity."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_get_relevant_uses_cosine_similarity():
    """precognition.py get_relevant() must use cosine_similarity for ranking."""
    source_path = Path(__file__).resolve().parent.parent / "nima_core" / "precognition.py"
    assert source_path.exists(), f"precognition.py not found: {source_path}"

    source = source_path.read_text()

    # Must import or reference cosine_similarity
    assert "cosine_similarity" in source, (
        "precognition.py does not reference cosine_similarity"
    )

    # Must be used inside get_relevant
    # Find the get_relevant method body
    idx = source.find("def get_relevant")
    assert idx >= 0, "get_relevant() method not found in precognition.py"

    # Check cosine_similarity appears after get_relevant definition
    method_body = source[idx:]
    assert "cosine_similarity" in method_body, (
        "cosine_similarity not used within get_relevant() method"
    )


def test_get_relevant_imports_embed():
    """get_relevant() should import embed for generating task embeddings."""
    source_path = Path(__file__).resolve().parent.parent / "nima_core" / "precognition.py"
    source = source_path.read_text()

    idx = source.find("def get_relevant")
    method_body = source[idx:]

    assert "embed" in method_body, (
        "get_relevant() does not reference embed function"
    )
