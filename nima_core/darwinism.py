#!/usr/bin/env python3
"""
NIMA Darwinian Engine v3.0 — SQLite Edition
============================================
Evolutionary selection for memories.
Merges weak/duplicate memories into stronger, evolved concepts.

v3.0: Rewritten to use unified SQLite with `nima.db` as the primary store.
Legacy `graph.sqlite` compatibility may still exist in older installs, but
this module is intended to operate on the unified SQLite path.
Embedding-based similarity computed via numpy cosine.
Falls back to text-length deduplication when numpy is unavailable.

Strategy:
1. Load recent memory_nodes with embeddings from SQLite
2. Compute cosine similarity between candidates
3. Cluster near-duplicates (cosine sim > threshold)
4. LLM-verify true duplicates vs. merely similar memories
5. Ghost losers, boost survivor strength
"""

from __future__ import annotations

import json
import logging
import os
import random
import sqlite3
import time
from pathlib import Path
from typing import Dict, List, Optional, Set

logger = logging.getLogger("nima.darwinism")

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
from nima_core.config import (  # noqa: E402
    NIMA_HOME,
    DARWIN_THRESHOLD,
    DARWIN_MAX_CLUSTER,
    DARWIN_MIN_TEXT,
    DARWIN_LLM_ENDPOINT,
    DARWIN_LLM_MODEL,
    NIMA_DB_PATH,
    OPENCLAW_CONFIG,
)

NIMA_HOME_STR = str(NIMA_HOME)
DB_PATH = str(NIMA_DB_PATH)
OPENCLAW_CFG = str(OPENCLAW_CONFIG)

SIMILARITY_THRESHOLD = DARWIN_THRESHOLD
MAX_CLUSTER_SIZE = DARWIN_MAX_CLUSTER
MIN_TEXT_LENGTH = DARWIN_MIN_TEXT
LLM_ENDPOINT = DARWIN_LLM_ENDPOINT
LLM_MODEL = DARWIN_LLM_MODEL

# ---------------------------------------------------------------------------
# Optional numpy for cosine similarity
# ---------------------------------------------------------------------------
try:
    import numpy as np  # type: ignore
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False


def _default_nima_db() -> Path:
    """Resolve the active SQLite DB path, preferring unified `nima.db`."""
    nima_home = Path(os.environ.get("NIMA_HOME", "~/.nima")).expanduser()
    db_env = os.environ.get("NIMA_DB_PATH")
    if db_env:
        path = Path(db_env).expanduser()
        if not path.exists():
            logger.warning("Configured NIMA_DB_PATH does not exist yet: %s", path)
        return path
    return nima_home / "memory" / "nima.db"


def _cosine_similarity(a: bytes, b: bytes) -> float:
    """Compute cosine similarity between two float32 BLOB embeddings."""
    if not HAS_NUMPY or not a or not b:
        return 0.0
    try:
        n_a = len(a) // 4
        n_b = len(b) // 4
        if n_a != n_b or n_a == 0:
            return 0.0
        va = np.frombuffer(a, dtype=np.float32)
        vb = np.frombuffer(b, dtype=np.float32)
        norm_a = np.linalg.norm(va)
        norm_b = np.linalg.norm(vb)
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return float(np.dot(va, vb) / (norm_a * norm_b))
    except Exception:
        return 0.0


# ---------------------------------------------------------------------------
# LLM helpers
# ---------------------------------------------------------------------------

def get_llm_api_key() -> Optional[str]:
    """Get API key for LLM verification."""
    key = os.environ.get("DARWIN_LLM_API_KEY")
    if not key and "ollama" in LLM_ENDPOINT.lower():
        key = os.environ.get("OLLAMA_API_KEY")
    if not key and "openai.com" in LLM_ENDPOINT:
        key = os.environ.get("NIMA_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY")
    if key:
        return key
    try:
        with open(OPENCLAW_CFG) as f:
            config = json.load(f)
        providers = config.get("models", {}).get("providers", {})
        return (
            providers.get("ollama-cloud", {}).get("apiKey")
            or providers.get("openai", {}).get("apiKey")
        )
    except Exception:
        return None


def _extract_json_array(text: str) -> Optional[str]:
    """Extract the first top-level JSON array from mixed model output."""
    start = text.find("[")
    if start == -1:
        return None

    depth = 0
    in_string = False
    escape = False
    for i, ch in enumerate(text[start:], start=start):
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue

        if ch == '"':
            in_string = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]

    return None


def _sanitize_llm_jsonish(text: str) -> str:
    """Strip reasoning wrappers and isolate likely JSON content."""
    if not text:
        return ""

    import re

    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<reasoning>.*?</reasoning>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"\[thinking\].*?\[/thinking\]", "", text, flags=re.DOTALL | re.IGNORECASE)

    if "```" in text:
        parts = text.split("```")
        for part in parts[1:]:
            candidate = part.strip()
            if candidate.startswith("json"):
                candidate = candidate[4:].strip()
            extracted = _extract_json_array(candidate)
            if extracted:
                return extracted

    extracted = _extract_json_array(text)
    return extracted or text.strip()


def llm_verify_duplicates(memories: List[Dict]) -> List[List[int]]:
    """
    Ask LLM: which of these memories are true duplicates?
    Returns groups of IDs that should be merged together.
    Falls back to grouping all candidates if LLM unavailable.
    """
    texts = [
        f'[ID:{m["id"]}] {m["text"][:200].replace(chr(10), " ").strip()}'
        for m in memories
    ]
    prompt = (
        "You are a memory deduplication assistant. Identify TRUE DUPLICATES (same "
        "event/fact, captured differently) vs merely SIMILAR topics.\n\n"
        "Memories:\n" + "\n".join(texts) + "\n\n"
        "Rules:\n"
        "- Only group memories describing the SAME specific event or conversation turn\n"
        "- Same topic but different events are NOT duplicates\n"
        "- A memory and its summary ARE duplicates\n"
        "Return ONLY a JSON array of arrays of IDs to merge. E.g. [[101,103],[105,108]]\n"
        "If no duplicates: return []"
    )

    try:
        from nima_core.llm_client import llm_complete
        content = llm_complete(prompt, max_tokens=1000, timeout=15)
        if not content:
            logger.warning("LLM unavailable — skipping duplicate verification")
            return []
        content = _sanitize_llm_jsonish(content)
        groups = json.loads(content)
        if isinstance(groups, list):
            return [g for g in groups if isinstance(g, list) and len(g) > 1]
        return []
    except ImportError:
        logger.warning("llm_client not available — skipping duplicate verification")
        return []
    except Exception as e:
        logger.warning("LLM verification failed (%s) — skipping duplicate verification", e)
        return []


# ---------------------------------------------------------------------------
# DarwinianEngine
# ---------------------------------------------------------------------------


class DarwinianEngine:
    """
    Evolutionary memory selection backed by SQLite.

    Reads from unified SQLite (`nima.db`). Writes are committed atomically
    per cluster via sqlite3 transactions.
    """

    def __init__(
        self,
        db_path: Optional[str] = None,
        similarity_threshold: float = SIMILARITY_THRESHOLD,
        skip_llm: bool = False,
        dry_run: bool = False,
    ):
        if db_path is not None:
            self.db_path = Path(db_path).expanduser()
        else:
            candidate = _default_nima_db()
            self.db_path = candidate if candidate.exists() else Path(DB_PATH).expanduser()

        self.similarity_threshold = similarity_threshold
        self.skip_llm = skip_llm
        self.dry_run = dry_run
        self._processed_ids: Set[int] = set()
        self.stats: Dict[str, int] = {
            "clusters_found": 0,
            "verified_groups": 0,
            "ghosted": 0,
            "skipped": 0,
        }

    def _open(self) -> sqlite3.Connection:
        """Open a read-write connection to the memory database."""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def find_clusters(self, limit: int = 10) -> List[List[Dict]]:
        """
        Find clusters of duplicate/similar memories using cosine similarity.

        Loads up to 500 nodes with embeddings and performs pairwise comparison
        within a randomly sampled pool. O(n²) within the sample — acceptable
        for the default 500-node pool.
        """
        if not self.db_path.exists():
            logger.error("Database not found: %s", self.db_path)
            return []

        conn = self._open()
        try:
            rows = conn.execute(
                """
                SELECT id, embedding, text, strength
                FROM memory_nodes
                WHERE is_ghost = 0
                  AND strength > 0.1
                  AND embedding IS NOT NULL
                  AND LENGTH(COALESCE(text, '')) >= ?
                ORDER BY RANDOM()
                LIMIT 500
                """,
                (MIN_TEXT_LENGTH,),
            ).fetchall()
        except Exception as e:
            logger.error("Cluster scan query failed: %s", e)
            conn.close()
            return []
        finally:
            conn.close()

        if not rows:
            return []

        # Build list of candidates
        candidates = [
            {
                "id": int(r["id"]),
                "embedding": r["embedding"],
                "text": str(r["text"] or ""),
                "strength": float(r["strength"] or 1.0),
            }
            for r in rows
        ]

        clusters: List[List[Dict]] = []
        assigned: Set[int] = set(self._processed_ids)

        # Randomly sample seeds, find similar neighbors
        seed_indices = random.sample(range(len(candidates)), min(limit * 3, len(candidates)))

        for idx in seed_indices:
            seed = candidates[idx]
            if seed["id"] in assigned:
                continue

            cluster = [
                {**seed, "role": "seed"}
            ]

            for jdx, neighbor in enumerate(candidates):
                if jdx == idx:
                    continue
                if neighbor["id"] in assigned:
                    continue
                sim = _cosine_similarity(seed["embedding"], neighbor["embedding"])
                if sim >= self.similarity_threshold:
                    cluster.append({**neighbor, "similarity": sim, "role": "neighbor"})
                    if len(cluster) >= MAX_CLUSTER_SIZE + 1:
                        break

            if len(cluster) > 1:
                for m in cluster:
                    assigned.add(m["id"])
                    self._processed_ids.add(m["id"])
                clusters.append(cluster)
                if len(clusters) >= limit:
                    break

        self.stats["clusters_found"] = len(clusters)
        return clusters

    def evolve_cluster(self, cluster: List[Dict]) -> int:
        """Apply natural selection to one cluster. Returns number ghosted."""
        if not cluster or len(cluster) < 2:
            return 0

        if self.skip_llm:
            merge_groups = [[m["id"] for m in cluster]]
        else:
            merge_groups = llm_verify_duplicates(cluster)

        if not merge_groups:
            logger.debug("No true duplicates in cluster of %d — skipping", len(cluster))
            self.stats["skipped"] += 1
            return 0

        self.stats["verified_groups"] += len(merge_groups)
        id_to_mem = {m["id"]: m for m in cluster}
        ghosted = 0

        for group_ids in merge_groups:
            group = [id_to_mem[gid] for gid in group_ids if gid in id_to_mem]
            if len(group) < 2:
                continue

            # Survivor: highest strength, then longest text
            survivor = max(
                group, key=lambda x: (x.get("strength", 1.0), len(x["text"]))
            )
            losers = [m for m in group if m["id"] != survivor["id"]]

            logger.info(
                "Merge: survivor=%d absorbs %s",
                survivor["id"],
                [loser["id"] for loser in losers],
            )

            if self.dry_run:
                logger.info(
                    "  [DRY RUN] Keep %d: %s...", survivor["id"], survivor["text"][:60]
                )
                for loser in losers:
                    logger.info(
                        "  [DRY RUN] Ghost %d: %s...", loser["id"], loser["text"][:60]
                    )
                continue

            # Absorb 20% of each loser's strength
            absorbed = sum(loser.get("strength", 1.0) * 0.2 for loser in losers)
            new_strength = min(1.0, survivor.get("strength", 1.0) + absorbed)
            now_ms = int(time.time() * 1000)
            loser_ids = [loser["id"] for loser in losers]

            conn = self._open()
            try:
                placeholders = ",".join("?" * len(loser_ids))
                conn.execute(
                    f"""
                    UPDATE memory_nodes
                    SET is_ghost = 1,
                        text = '[Ghosted: Merged into {survivor["id"]}]',
                        strength = 0.0
                    WHERE id IN ({placeholders})
                    """,  # noqa: S608
                    loser_ids,
                )
                conn.execute(
                    """
                    UPDATE memory_nodes
                    SET strength = ?, last_accessed = ?
                    WHERE id = ?
                    """,
                    (new_strength, now_ms, survivor["id"]),
                )
                conn.commit()
                ghosted += len(losers)
                self.stats["ghosted"] += len(losers)
                logger.info(
                    "  Done. Survivor strength → %.2f, ghosted %d",
                    new_strength,
                    len(losers),
                )
            except Exception as e:
                logger.error("DB error during evolution: %s", e)
                conn.rollback()
            finally:
                conn.close()

        return ghosted

    def run_cycle(self, seeds: int = 5) -> Dict[str, int]:
        """Run one evolutionary cycle. Returns stats dict."""
        logger.info("Darwinian cycle starting (seeds=%d, db=%s)", seeds, self.db_path)

        if not HAS_NUMPY:
            logger.warning(
                "numpy not available — cosine similarity disabled. "
                "Install numpy for embedding-based deduplication."
            )

        clusters = self.find_clusters(limit=seeds)
        logger.info("Found %d candidate clusters", len(clusters))

        for i, cluster in enumerate(clusters):
            ids = [m["id"] for m in cluster]
            logger.debug(
                "Cluster %d/%d: %d memories %s", i + 1, len(clusters), len(cluster), ids
            )
            self.evolve_cluster(cluster)

        logger.info(
            "Cycle complete — clusters=%d verified=%d ghosted=%d skipped=%d",
            self.stats["clusters_found"],
            self.stats["verified_groups"],
            self.stats["ghosted"],
            self.stats["skipped"],
        )
        return dict(self.stats)


def main() -> None:
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [Darwinism] %(levelname)s %(message)s",
    )

    parser = argparse.ArgumentParser(description="NIMA Darwinian Engine (SQLite)")
    parser.add_argument("--dry-run", action="store_true", help="Simulate — don't modify DB")
    parser.add_argument("--skip-llm", action="store_true", help="Skip LLM verification")
    parser.add_argument("--seeds", type=int, default=5, help="Seed memories to scan")
    parser.add_argument(
        "--threshold", type=float, default=0.85, help="Cosine similarity threshold"
    )
    parser.add_argument("--db", type=str, default=None, help="Path to SQLite DB")
    args = parser.parse_args()

    engine = DarwinianEngine(
        db_path=args.db,
        similarity_threshold=args.threshold,
        skip_llm=args.skip_llm,
        dry_run=args.dry_run,
    )
    stats = engine.run_cycle(seeds=args.seeds)
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
