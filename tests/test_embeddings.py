"""
Tests for nima_core.embeddings
================================
Unit + integration tests for the canonical NIMA embedding module.

Run:
    pytest tests/test_embeddings.py -v

Integration tests (real Ollama) are auto-skipped if Ollama is not reachable.
"""

from __future__ import annotations

import struct
from unittest.mock import MagicMock, patch

import pytest

# ── Import under test ─────────────────────────────────────────────────────────

from nima_core.embeddings import (
    EMBEDDING_DIM,
    EMBEDDING_MODEL,
    OLLAMA_BASE_URL,
    bytes_to_embedding,
    cosine_similarity,
    embed,
    embed_batch,
    embed_to_bytes,
    is_ollama_available,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _fake_response(embeddings: list[list[float]]) -> bytes:
    """Build a JSON body that mimics Ollama /api/embed response."""
    import json

    return json.dumps({"embeddings": embeddings}).encode()


def _make_fake_vec(dim: int = EMBEDDING_DIM) -> list[float]:
    return [float(i % 100) / 100.0 for i in range(dim)]


# ── Constants sanity check ────────────────────────────────────────────────────

def test_constants():
    assert EMBEDDING_MODEL == "nomic-embed-text"
    assert EMBEDDING_DIM == 768
    # OLLAMA_BASE_URL is read from NIMA_OLLAMA_BASE_URL env var at import time;
    # assert it is a non-empty HTTP URL rather than a hardcoded hostname so
    # the test passes regardless of the deployment target.
    assert OLLAMA_BASE_URL.startswith("http"), (
        f"OLLAMA_BASE_URL must be an HTTP URL, got: {OLLAMA_BASE_URL!r}"
    )
    assert "11434" in OLLAMA_BASE_URL, (
        f"OLLAMA_BASE_URL must contain the default Ollama port 11434, got: {OLLAMA_BASE_URL!r}"
    )


# ── BLOB roundtrip ────────────────────────────────────────────────────────────

def test_embed_to_bytes_roundtrip():
    """encode → decode must be lossless for any float list."""
    original = _make_fake_vec(768)

    # Pack manually (same way embed_to_bytes would)
    blob = struct.pack(f"{len(original)}f", *original)
    recovered = bytes_to_embedding(blob)

    assert len(recovered) == 768
    for a, b in zip(original, recovered, strict=True):
        assert abs(a - b) < 1e-6, f"Mismatch at index: {a} != {b}"


def test_bytes_to_embedding_length():
    blob = struct.pack("768f", *[0.0] * 768)
    vec = bytes_to_embedding(blob)
    assert len(vec) == 768


# ── embed() — mocked ─────────────────────────────────────────────────────────

def test_embed_returns_768d_mocked():
    """embed() should return a 768-float list (mocked Ollama)."""
    fake_vec = _make_fake_vec(768)
    fake_body = _fake_response([fake_vec])

    mock_resp = MagicMock()
    mock_resp.read.return_value = fake_body
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=mock_resp):
        result = embed("hello world")

    assert isinstance(result, list)
    assert len(result) == 768
    assert all(isinstance(v, float) for v in result)


def test_embed_empty_string_returns_zero_vector():
    """Empty/whitespace text should return a zero vector without calling Ollama."""
    result = embed("")
    assert len(result) == EMBEDDING_DIM
    assert all(v == 0.0 for v in result)

    result2 = embed("   ")
    assert len(result2) == EMBEDDING_DIM
    assert all(v == 0.0 for v in result2)


# ── embed_batch() — mocked ────────────────────────────────────────────────────

def test_embed_batch_mocked():
    """embed_batch() should return a list of lists."""
    texts = ["hello", "world", "foo"]
    fake_vecs = [_make_fake_vec(768) for _ in texts]
    fake_body = _fake_response(fake_vecs)

    mock_resp = MagicMock()
    mock_resp.read.return_value = fake_body
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=mock_resp):
        results = embed_batch(texts)

    assert isinstance(results, list)
    assert len(results) == 3
    for vec in results:
        assert len(vec) == 768


def test_embed_batch_empty_list():
    result = embed_batch([])
    assert result == []


def test_embed_batch_preserves_empty_as_zero():
    """Empty strings in a batch should yield zero vectors."""
    fake_vecs = [_make_fake_vec(768), _make_fake_vec(768)]
    fake_body = _fake_response(fake_vecs)

    mock_resp = MagicMock()
    mock_resp.read.return_value = fake_body
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=mock_resp):
        results = embed_batch(["hello", ""])

    assert len(results) == 2
    # Second entry (empty string) should be all zeros
    assert all(v == 0.0 for v in results[1])


# ── embed_to_bytes() — mocked ────────────────────────────────────────────────

def test_embed_to_bytes_returns_bytes_mocked():
    fake_vec = _make_fake_vec(768)
    fake_body = _fake_response([fake_vec])

    mock_resp = MagicMock()
    mock_resp.read.return_value = fake_body
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=mock_resp):
        blob = embed_to_bytes("test text")

    assert isinstance(blob, bytes)
    assert len(blob) == 768 * 4  # 768 float32s = 3072 bytes


# ── cosine_similarity ─────────────────────────────────────────────────────────

def test_cosine_similarity_identical():
    v = [1.0, 0.0, 0.0]
    assert abs(cosine_similarity(v, v) - 1.0) < 1e-6


def test_cosine_similarity_orthogonal():
    a = [1.0, 0.0]
    b = [0.0, 1.0]
    assert abs(cosine_similarity(a, b)) < 1e-6


def test_cosine_similarity_zero_vector():
    a = [0.0, 0.0]
    b = [1.0, 0.0]
    assert cosine_similarity(a, b) == 0.0


# ── Error handling ────────────────────────────────────────────────────────────

def test_embed_raises_on_ollama_unavailable():
    import urllib.error

    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("refused")):
        with pytest.raises(RuntimeError, match="Ollama unreachable"):
            embed("some text")


def test_embed_raises_on_bad_response():
    import json

    bad_body = json.dumps({"unexpected": "format"}).encode()

    mock_resp = MagicMock()
    mock_resp.read.return_value = bad_body
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = MagicMock(return_value=False)

    with patch("urllib.request.urlopen", return_value=mock_resp):
        with pytest.raises(RuntimeError, match="no 'embeddings' key|Ollama returned"):
            embed("some text")


# ── Integration tests (real Ollama) ──────────────────────────────────────────

@pytest.fixture(scope="session")
def ollama_available():
    """Skip integration tests if Ollama is not reachable."""
    available = is_ollama_available()
    if not available:
        pytest.skip("Ollama not reachable at http://localhost:11434 — skipping integration tests")
    return True


def test_embed_returns_768d_integration(ollama_available):
    """Real Ollama: embed() must return exactly 768 floats."""
    result = embed("NIMA memory test")
    assert isinstance(result, list)
    assert len(result) == 768
    assert all(isinstance(v, float) for v in result)


def test_embed_batch_integration(ollama_available):
    """Real Ollama: embed_batch() returns list of 768D lists."""
    texts = ["hello world", "memory and cognition", "nomic embed test"]
    results = embed_batch(texts)
    assert len(results) == 3
    for vec in results:
        assert len(vec) == 768


def test_embed_to_bytes_roundtrip_integration(ollama_available):
    """Real Ollama: encode → decode roundtrip must be lossless."""
    blob = embed_to_bytes("NIMA roundtrip test")
    assert isinstance(blob, bytes)
    assert len(blob) == 768 * 4

    recovered = bytes_to_embedding(blob)
    assert len(recovered) == 768
    # Reconstruct blob and compare
    re_blob = struct.pack(f"{len(recovered)}f", *recovered)
    assert blob == re_blob
