#!/usr/bin/env python3
"""
LLM-Based Affective Reprocessing
=================================

Reprocesses existing memories using LLM classification instead of keyword
matching. Produces much more accurate Panksepp 7-affect vectors.

Uses Ollama (local, free) via the OpenAI-compatible endpoint.

Usage:
    # Dry run — preview 5 memories
    python scripts/reprocess_affect_llm.py --dry-run --limit 5

    # Process all user memories
    python scripts/reprocess_affect_llm.py --live

    # Process only untagged or keyword-tagged memories
    python scripts/reprocess_affect_llm.py --live --reprocess-all

    # Use a specific model
    python scripts/reprocess_affect_llm.py --live --model qwen3.5:cloud
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import sys

from nima_core.storage import open_nima_db
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

# Resolve model and API config from env — never hardcode
_AFFECT_MODEL = os.environ.get("NIMA_AFFECT_MODEL") or os.environ.get("NIMA_LLM_MODEL") or ""
_OLLAMA_BASE = os.environ.get("NIMA_OLLAMA_BASE_URL", "http://localhost:11434").rstrip("/")
_LLM_BASE = os.environ.get("NIMA_LLM_BASE_URL", "").rstrip("/")
_LLM_KEY = os.environ.get("NIMA_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
_LLM_PROVIDER = os.environ.get("NIMA_LLM_PROVIDER", "openai")

sys.path.insert(0, str(Path(__file__).parent.parent))

from nima_core.config import NIMA_DB_PATH

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("affect_llm_reprocess")

AFFECTS_ORDER = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]

CLASSIFICATION_PROMPT = """Classify the emotional content of this message using Panksepp's 7 primary affect systems. Return ONLY a JSON object with float values 0.0-1.0 for each affect.

The 7 affects:
- SEEKING: curiosity, exploration, anticipation, interest
- RAGE: anger, frustration, boundary violation, irritation
- FEAR: threat detection, anxiety, worry, nervousness
- LUST: desire, attraction, passion, longing
- CARE: nurturing, love, protection, gratitude, warmth
- PANIC: separation distress, grief, loss, sadness, loneliness
- PLAY: joy, humor, social bonding, excitement, fun

Rules:
- Most messages have 1-2 dominant affects and low values elsewhere
- Neutral/factual messages should have all values below 0.15
- Questions can be SEEKING but only if genuinely curious, not routine
- "help" from a user means they need CARE, not that they are caring
- Sarcasm, frustration disguised as humor = RAGE not PLAY
- Consider the OVERALL emotional tone, not individual word matches

Message: "{text}"

Respond with ONLY valid JSON, no explanation:
{{"SEEKING": 0.0, "RAGE": 0.0, "FEAR": 0.0, "LUST": 0.0, "CARE": 0.0, "PANIC": 0.0, "PLAY": 0.0}}"""


def _llm_classify(text: str, model: str, base_url: str, api_key: str = "") -> Optional[Dict[str, float]]:
    """Classify a single text via OpenAI-compatible API (Ollama or remote LLM)."""
    # Truncate very long texts
    if len(text) > 1000:
        text = text[:1000] + "..."

    safe_text = (
        text.replace("{", "{{")
            .replace("}", "}}")
            .replace('"', '\\"')
    )
    prompt = CLASSIFICATION_PROMPT.format(text=safe_text)

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        resp = requests.post(
            f"{base_url}/chat/completions",
            json={
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 150,
            },
            headers=headers,
            timeout=30,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"].strip()

        # Extract JSON from response (handle markdown code blocks)
        if "```" in content:
            content = content.split("```")[1]
            if content.startswith("json"):
                content = content[4:]
            content = content.strip()

        result = json.loads(content)

        # Validate and clamp
        affects = {}
        for name in AFFECTS_ORDER:
            val = float(result.get(name, 0.0))
            affects[name] = max(0.0, min(1.0, val))

        return affects

    except (requests.RequestException, json.JSONDecodeError, KeyError, ValueError) as exc:
        logger.warning(f"LLM classification failed ({type(exc).__name__}): {exc}")
        return None


def _determine_valence(affects: Dict[str, float]) -> str:
    positive = affects.get("SEEKING", 0) + affects.get("LUST", 0) + affects.get("CARE", 0) + affects.get("PLAY", 0)
    negative = affects.get("RAGE", 0) + affects.get("FEAR", 0) + affects.get("PANIC", 0)
    if positive > negative + 0.05:
        return "positive"
    elif negative > positive + 0.05:
        return "negative"
    return "neutral"


def get_memories_to_process(
    conn: sqlite3.Connection,
    reprocess_all: bool = False,
    limit: Optional[int] = None,
) -> List[Tuple[int, str, str]]:
    """Get memories to reprocess.

    Args:
        reprocess_all: If True, reprocess ALL user memories (overwrite existing tags).
                       If False, only process untagged memories.
        limit: Max memories to process.
    """
    if reprocess_all:
        query = """
            SELECT id, text, who FROM memory_nodes
            WHERE text IS NOT NULL AND text != '' AND LENGTH(text) > 20
            ORDER BY timestamp DESC
        """
    else:
        query = """
            SELECT mn.id, mn.text, mn.who FROM memory_nodes mn
            LEFT JOIN memory_affective_tags mat ON mn.id = mat.memory_id
            WHERE mn.text IS NOT NULL AND mn.text != '' AND LENGTH(mn.text) > 20
            AND mat.memory_id IS NULL
            ORDER BY mn.timestamp DESC
        """

    params = []
    if limit:
        query += " LIMIT ?"
        params.append(limit)

    return conn.execute(query, params).fetchall()


def process_memory(
    conn: sqlite3.Connection,
    memory_id: int,
    text: str,
    model: str,
    base_url: str,
    dry_run: bool = True,
    api_key: str = "",
) -> Optional[Dict[str, Any]]:
    """Classify and store affect for a single memory."""
    affects = _llm_classify(text, model, base_url, api_key)
    if not affects:
        return None

    affect_vector = [affects.get(a, 0.0) for a in AFFECTS_ORDER]
    dominant_idx = affect_vector.index(max(affect_vector))
    dominant = AFFECTS_ORDER[dominant_idx]
    intensity = affect_vector[dominant_idx]
    valence = _determine_valence(affects)
    affect_json = json.dumps(affects)

    if not dry_run:
        # Upsert memory_affective_tags
        conn.execute(
            """INSERT INTO memory_affective_tags
               (memory_id, affect_vector, dominant_affect, intensity, valence, captured_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(memory_id) DO UPDATE SET
               affect_vector = excluded.affect_vector,
               dominant_affect = excluded.dominant_affect,
               intensity = excluded.intensity,
               valence = excluded.valence,
               captured_at = excluded.captured_at""",
            (memory_id, json.dumps(affect_vector), dominant, intensity, valence,
             int(time.time())),
        )

        # Update affect_json on the memory node itself
        conn.execute(
            "UPDATE memory_nodes SET affect_json = ? WHERE id = ?",
            (affect_json, memory_id),
        )

    return {
        "memory_id": memory_id,
        "dominant": dominant,
        "intensity": round(intensity, 3),
        "valence": valence,
        "affects": {k: round(v, 3) for k, v in affects.items()},
        "text_preview": text[:60] + "..." if len(text) > 60 else text,
    }


def run(
    dry_run: bool = True,
    reprocess_all: bool = False,
    limit: Optional[int] = None,
    model: str = _AFFECT_MODEL,
    base_url: str = "",
    api_key: str = _LLM_KEY,
    batch_size: int = 50,
):
    if not model:
        logger.error("No model configured. Set NIMA_AFFECT_MODEL or NIMA_LLM_MODEL in ~/.nima/.env")
        sys.exit(1)

    # Resolve base_url: prefer explicit arg, then main LLM base if set, else Ollama
    if not base_url:
        base_url = _LLM_BASE if _LLM_BASE else f"{_OLLAMA_BASE}/v1"

    logger.info("=" * 60)
    logger.info("LLM Affective Reprocessing")
    logger.info("=" * 60)
    logger.info(f"Mode: {'DRY RUN' if dry_run else 'LIVE'}")
    logger.info(f"Model: {model}")
    logger.info(f"Reprocess all: {reprocess_all}")
    logger.info(f"Database: {NIMA_DB_PATH}")
    logger.info("=" * 60)

    conn = open_nima_db(NIMA_DB_PATH, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")

    memories = get_memories_to_process(conn, reprocess_all, limit)
    total = len(memories)
    logger.info(f"Found {total} memories to process")

    if total == 0:
        logger.info("Nothing to do.")
        conn.close()
        return

    stats = {"processed": 0, "failed": 0, "distribution": {}}
    t0 = time.time()

    for i, (mid, text, _who) in enumerate(memories):
        result = process_memory(conn, mid, text, model, base_url, dry_run, api_key)

        if result:
            stats["processed"] += 1
            d = result["dominant"]
            stats["distribution"][d] = stats["distribution"].get(d, 0) + 1

            if i < 10 or i % 100 == 0:
                logger.info(
                    f"  [{i+1}/{total}] #{mid} {result['dominant']:8s} "
                    f"({result['intensity']:.2f}, {result['valence']:8s}) "
                    f"| {result['text_preview']}"
                )
        else:
            stats["failed"] += 1
            logger.warning(f"  [{i+1}/{total}] #{mid} FAILED")

        # Commit every batch_size
        if not dry_run and (i + 1) % batch_size == 0:
            conn.commit()
            elapsed = time.time() - t0
            rate = (i + 1) / elapsed
            logger.info(f"  Committed batch. {i+1}/{total} done. {rate:.1f} mem/s")

    if not dry_run:
        conn.commit()

    conn.close()
    elapsed = time.time() - t0

    logger.info("=" * 60)
    logger.info("RESULTS")
    logger.info("=" * 60)
    logger.info(f"Processed: {stats['processed']}")
    logger.info(f"Failed: {stats['failed']}")
    logger.info(f"Time: {elapsed:.1f}s ({stats['processed']/max(1,elapsed):.1f} mem/s)")
    logger.info("")
    logger.info("Affect distribution:")
    for affect, count in sorted(stats["distribution"].items(), key=lambda x: x[1], reverse=True):
        pct = count / max(1, stats["processed"]) * 100
        bar = "#" * int(pct / 2)
        logger.info(f"  {affect:8s}: {count:4d} ({pct:5.1f}%) {bar}")


def main():
    parser = argparse.ArgumentParser(description="LLM-based affective reprocessing")
    parser.add_argument("--live", action="store_true", help="Write changes (default: dry-run)")
    parser.add_argument("--reprocess-all", action="store_true",
                        help="Reprocess ALL user memories, overwriting existing tags")
    parser.add_argument("--limit", type=int, help="Max memories to process")
    parser.add_argument("--model", default=_AFFECT_MODEL,
                        help=f"LLM model (env: NIMA_AFFECT_MODEL or NIMA_LLM_MODEL, current: {_AFFECT_MODEL or 'not set'})")
    parser.add_argument("--base-url", default="",
                        help="API base URL (env: NIMA_LLM_BASE_URL or NIMA_OLLAMA_BASE_URL; auto-detected if not set)")
    parser.add_argument("--api-key", default=_LLM_KEY,
                        help="API key (env: NIMA_LLM_API_KEY or OPENAI_API_KEY)")
    parser.add_argument("--batch-size", type=int, default=50)

    args = parser.parse_args()

    run(
        dry_run=not args.live,
        reprocess_all=args.reprocess_all,
        limit=args.limit,
        model=args.model,
        base_url=args.base_url,
        api_key=args.api_key,
        batch_size=args.batch_size,
    )


if __name__ == "__main__":
    main()