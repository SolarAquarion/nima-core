#!/usr/bin/env python3
"""
NIMA Core — capture CLI
=======================
Capture memories directly to the unified database.

This module provides both CLI and programmatic interfaces for
storing memories without requiring a running NIMA API server.

Usage (CLI):
    nima-capture "Fixed AtlasDB startup crash"
    nima-capture --type semantic "LadybugDB uses HNSW for vector search"

Usage (Python):
    from nima_core.cli.capture import capture_memory
    capture_memory("Fixed AtlasDB startup crash")
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any

from ..config import NIMA_DB_PATH, get_db_path
from ..storage.unified_db import (
    store_episodic_memory,
    get_unified_conn,
)


def capture_memory(
    text: str,
    memory_type: str = "episodic",
    who: str = "capture",
    importance: float = 0.5,
    affect: Optional[Dict[str, Any]] = None,
    session_key: Optional[str] = None,
    db_path: Optional[str] = None,
) -> int:
    """
    Capture a memory directly to the NIMA database.

    This function stores a memory without requiring the API server.
    It's used by the pruner, CLI, and any direct memory writes.

    Args:
        text: Memory content (what happened)
        memory_type: Type of memory (episodic, semantic, etc.)
        who: Source of the memory (user, agent, etc.)
        importance: Importance score 0.0-1.0
        affect: Optional affect/emotion data
        session_key: Optional session identifier
        db_path: Optional override for DB path

    Returns:
        Memory ID if successful, -1 on failure
    """
    db = db_path or str(get_db_path())

    # Ensure DB exists (get_unified_conn creates schema if needed)
    conn = get_unified_conn(db)

    # Store as contemplation memory (distillate style)
    timestamp = int(datetime.now().timestamp() * 1000)

    try:
        memory_id = store_episodic_memory(
            db_path=db,
            text=text,
            who=who,
            layer=memory_type,
            timestamp=timestamp,
            session_key=session_key or f"capture-{timestamp}",
            affect_json=json.dumps(affect) if affect else None,
        )
        return memory_id
    except Exception as e:
        print(f"❌ Failed to store memory: {e}", file=sys.stderr)
        return -1


def main() -> int:
    """CLI entry point for nima-capture."""
    parser = argparse.ArgumentParser(
        description="Capture memories to NIMA database",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "text",
        nargs="?",
        help="Memory text content",
    )
    parser.add_argument(
        "--type",
        choices=["episodic", "semantic", "profile", "skill", "contemplation"],
        default="episodic",
        help="Memory type (default: episodic)",
    )
    parser.add_argument(
        "--who",
        default="capture",
        help="Source of the memory (default: capture)",
    )
    parser.add_argument(
        "--importance",
        type=float,
        default=0.5,
        help="Importance score 0.0-1.0 (default: 0.5)",
    )
    parser.add_argument(
        "--session-key",
        help="Session identifier",
    )
    parser.add_argument(
        "--db-path",
        help="Override database path",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output (just return exit code)",
    )

    args = parser.parse_args()

    if not args.text:
        parser.error("Memory text is required")

    memory_id = capture_memory(
        text=args.text,
        memory_type=args.type,
        who=args.who,
        importance=args.importance,
        session_key=args.session_key,
        db_path=args.db_path,
    )

    if memory_id >= 0:
        if not args.quiet:
            print(f"✅ Stored memory (id={memory_id}): {args.text[:60]}...")
        return 0
    else:
        if not args.quiet:
            print("❌ Failed to store memory")
        return 1


if __name__ == "__main__":
    sys.exit(main())
