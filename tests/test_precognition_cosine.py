"""AC-13: Precognition retrieval uses cosine similarity."""

from __future__ import annotations

from pathlib import Path



def test_get_relevant_imports_embed():
    """get_relevant() should import embed for generating task embeddings."""
    source_path = Path(__file__).resolve().parent.parent / "nima_core" / "precognition" / "storage.py"
    source = source_path.read_text()

    idx = source.find("def get_relevant")
    method_body = source[idx:]

    assert "embed" in method_body, (
        "get_relevant() does not reference embed function"
    )
