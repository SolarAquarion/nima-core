"""
nima_core.embeddings
====================
Canonical embedding provider for NIMA — nomic-embed-text via Ollama.

All bots, all modules must import from here.
Do NOT call Voyage AI, OpenAI, or any external API directly.
See docs/EMBEDDING_STANDARD.md for the full standard.
"""
# EMBEDDING STANDARD: Use nima_core.embeddings — see docs/EMBEDDING_STANDARD.md

from __future__ import annotations

import json
import logging
import struct
import threading
import urllib.error
import urllib.request

from nima_core.config import NIMA_OLLAMA_BASE_URL as OLLAMA_BASE_URL

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────

EMBEDDING_MODEL = "nomic-embed-text"
EMBEDDING_DIM = 768

_EMBED_URL = f"{OLLAMA_BASE_URL}/api/embeddings"
_TIMEOUT = 3.0  # seconds — aligned with RRF vector signal budget
# NIMA NOTE: previously 1.0s but caused frequent timeouts on loaded Ollama hosts.
# Async retry still handles hard failures; this just reduces sync-path noise.

# ── LRU cache ────────────────────────────────────────────────────────────────

_EMBED_CACHE_MAX = 512
_embed_cache: "dict[str, list[float]]" = {}
_embed_cache_order: list[str] = []
_embed_cache_lock = threading.Lock()


def _embed_cache_get(text: str) -> "list[float] | None":
    with _embed_cache_lock:
        return _embed_cache.get(text)


def _embed_cache_put(text: str, value: list[float]) -> None:
    with _embed_cache_lock:
        if text in _embed_cache:
            return
        _embed_cache[text] = value
        _embed_cache_order.append(text)
        while len(_embed_cache_order) > _EMBED_CACHE_MAX:
            evict = _embed_cache_order.pop(0)
            _embed_cache.pop(evict, None)


def _embed_cache_clear() -> None:
    """TESTS ONLY."""
    with _embed_cache_lock:
        _embed_cache.clear()
        _embed_cache_order.clear()


# ── Core functions ────────────────────────────────────────────────────────────


def embed(text: str) -> list[float]:
    """Generate embedding via Ollama nomic-embed-text.

    Returns a 768-dimensional float list. Results are memoized in a
    process-wide LRU (512 entries) so repeated queries skip the
    HTTP round-trip.

    Raises:
        RuntimeError: If Ollama is unreachable or returns an error.
    """
    if not text or not text.strip():
        return [0.0] * EMBEDDING_DIM

    cached = _embed_cache_get(text)
    if cached is not None:
        return cached

    results = embed_batch([text])
    vec = results[0]
    _embed_cache_put(text, vec)
    return vec


def embed_batch(texts: list[str]) -> list[list[float]]:
    """Batch embed a list of texts.

    Uses Ollama /api/embeddings with "prompt" field (single string).
    Ollama's /api/embeddings does not support true batching - we call
    sequentially for each text.

    Empty/whitespace texts are replaced with zero vectors.

    Returns:
        List of 768-dimensional float lists, one per input text.

    Raises:
        RuntimeError: If Ollama is unreachable or returns an error.
    """
    if not texts:
        return []

    results_list: list[list[float]] = []
    for i, txt in enumerate(texts):
        # Return zero vector for empty/whitespace strings to preserve contract
        if not txt or not txt.strip():
            results_list.append([0.0] * EMBEDDING_DIM)
            continue

        payload = json.dumps(
            {"model": EMBEDDING_MODEL, "prompt": txt, "keep_alive": -1}
        ).encode("utf-8")
        req = urllib.request.Request(
            _EMBED_URL,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
                data = json.loads(resp.read())
        except urllib.error.URLError as exc:
            raise RuntimeError(
                f"[nima_core.embeddings] Ollama unreachable at {_EMBED_URL}: {exc}"
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                f"[nima_core.embeddings] Embedding request failed: {exc}"
            ) from exc

        # Ollama /api/embeddings returns "embedding" (single prompt),
        # Ollama /api/embed returns "embeddings" (list). Accept both.
        embedding = data.get("embedding") or (data.get("embeddings") or [None])[0]
        if not embedding:
            raise RuntimeError(
                f"[nima_core.embeddings] Ollama returned no 'embeddings' key: {data}"
            )
        results_list.append(list(embedding))

    return results_list


def embed_to_bytes(text: str) -> bytes:
    """Return embedding as raw float32 bytes for SQLite BLOB storage."""
    vec = embed(text)
    return struct.pack(f"{len(vec)}f", *vec)


def bytes_to_embedding(blob: bytes) -> list[float]:
    """Decode a BLOB (raw float32 bytes) back to a float list."""
    n = len(blob) // 4
    return list(struct.unpack(f"{n}f", blob))


# ── Health check ──────────────────────────────────────────────────────────────


def is_ollama_available() -> bool:
    """Return True if Ollama is reachable and nomic-embed-text is available."""
    try:
        embed("ping")
        return True
    except RuntimeError:
        return False


# ── Cosine similarity (utility, no external deps) ────────────────────────────


def cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two float vectors."""
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(x * x for x in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


# ── sqlite-rembed integration ─────────────────────────────────────────────────


def register_rembed(conn: object) -> bool:  # conn: sqlite3.Connection
    """Load sqlite-rembed extension and register the Ollama nomic provider.

    Call this once after opening any SQLite connection that needs SQL-layer
    embedding (e.g. inside triggers or migrations).

    Returns True if registration succeeded, False if sqlite-rembed is not installed.

    Example::

        import sqlite3
        from nima_core.embeddings import register_rembed

        conn = sqlite3.connect(":memory:")
        conn.enable_load_extension(True)
        if register_rembed(conn):
            conn.execute("SELECT rembed('nomic', 'hello world')")
    """
    try:
        import sqlite_rembed  # type: ignore[import]

        sqlite_rembed.load(conn)
        conn.execute(
            """
            INSERT OR IGNORE INTO temp.rembed_clients(name, url, model)
            VALUES ('nomic', ?, ?)
            """,
            (f"{OLLAMA_BASE_URL}/api/embed", EMBEDDING_MODEL),
        )
        return True
    except ImportError:
        logger.debug("sqlite-rembed not installed — SQL-layer embedding unavailable")
        return False
    except Exception as exc:
        logger.warning("sqlite-rembed registration failed: %s", exc)
        return False


__all__ = [
    "EMBEDDING_MODEL",
    "EMBEDDING_DIM",
    "OLLAMA_BASE_URL",
    "embed",
    "embed_batch",
    "embed_to_bytes",
    "bytes_to_embedding",
    "cosine_similarity",
    "is_ollama_available",
    "register_rembed",
]
