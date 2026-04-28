#!/usr/bin/env python3
"""Repair ner_extraction_log schema — add any columns missing from the current definition.

The ner_extraction_log table in graph.sqlite gains columns via _ensure_column()
calls in MemoryGraph.__init__ (memory_graph.py). If the table was created with
an older build, those columns may be absent. Restarting the API server is the
normal fix, but this script provides a standalone repair path when the server
can't be restarted or the column drift is caught by doctor.sh.

Usage:
    python3 scripts/ops/repair_ner_log.py [--db PATH] [--dry-run]

Options:
    --db PATH    Path to graph.sqlite  (default: ~/.nima/memory/graph.sqlite)
    --dry-run    Show what would change without writing
"""

import argparse
import os
import sys

from nima_core.storage import open_nima_db

EXPECTED_COLUMNS: list[tuple[str, str]] = [
    ("memory_id",       "INTEGER"),
    ("text_hash",       "TEXT"),
    ("entities_found",  "INTEGER DEFAULT 0"),
    ("relations_found", "INTEGER DEFAULT 0"),
    ("model_used",      "TEXT"),
    ("latency_ms",      "INTEGER"),
    ("timestamp",       "TEXT"),
    ("attempted_at",    "TEXT"),
    ("status",          "TEXT"),
    ("error",           "TEXT"),
    ("entities_added",  "INTEGER"),
    ("relations_added", "INTEGER"),
]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--db",
        default=os.path.expanduser("~/.nima/memory/graph.sqlite"),
        help="Path to graph.sqlite",
    )
    parser.add_argument("--dry-run", action="store_true", help="Show changes without writing")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"❌ Database not found: {args.db}")
        return 1

    conn = open_nima_db(args.db, timeout=10.0)
    try:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "ner_extraction_log" not in tables:
            print("ℹ️  ner_extraction_log does not exist — nothing to repair (created on first NER run)")
            return 0

        existing = {r[1] for r in conn.execute("PRAGMA table_info(ner_extraction_log)").fetchall()}
        missing = [(col, typ) for col, typ in EXPECTED_COLUMNS if col not in existing]

        if not missing:
            print(f"✅ ner_extraction_log schema is up to date ({len(EXPECTED_COLUMNS)} columns)")
            return 0

        prefix = "[dry-run] " if args.dry_run else ""
        print(f"{prefix}Adding {len(missing)} missing column(s) to ner_extraction_log:")
        for col, typ in missing:
            print(f"  + {col}  {typ}")
            if not args.dry_run:
                conn.execute(f"ALTER TABLE ner_extraction_log ADD COLUMN {col} {typ}")

        if not args.dry_run:
            conn.commit()
            print(f"✅ Repair complete — {len(missing)} column(s) added")
        else:
            print("[dry-run] No changes written")

        return 0
    except Exception as exc:
        print(f"❌ Repair failed: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
