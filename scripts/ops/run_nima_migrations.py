#!/usr/bin/env python3
"""Apply pending nima.db migrations.

    python scripts/ops/run_nima_migrations.py            # apply
    python scripts/ops/run_nima_migrations.py --dry-run  # preview
    python scripts/ops/run_nima_migrations.py --status   # list pending only
"""
from __future__ import annotations

import argparse
import importlib as _il
import json as _json
import logging
import sys

from nima_core.config import NIMA_DB_PATH
from nima_core.storage.migrations.nima_runner import (
    DEFAULT_DB_PATH,
    get_pending,
    run,
)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=DEFAULT_DB_PATH, help="Path to nima.db")
    parser.add_argument("--dry-run", action="store_true", help="Preview only")
    parser.add_argument(
        "--status", action="store_true", help="List pending migrations and exit"
    )
    parser.add_argument(
        "--merge-graph",
        action="store_true",
        help="Run migration 007: merge memory_graph.db into nima.db (safe to re-run)",
    )
    args = parser.parse_args()

    if args.status:
        pending = get_pending(args.db)
        if not pending:
            print(f"{args.db}: up to date")
            return 0
        print(f"{args.db}: {len(pending)} pending migration(s):")
        for m in pending:
            print(f"  {m.version:03d}  {m.name}")
        return 0

    if args.merge_graph:
        _mod = _il.import_module("nima_core.storage.migrations.007_merge_memory_graph")
        result = _mod.run(args.db, dry_run=args.dry_run)
        print(_json.dumps(result, indent=2))
        raise SystemExit(0)

    results = run(nima_db_path=args.db, dry_run=args.dry_run)

    if not results:
        print(f"{args.db}: up to date")
        return 0

    for r in results:
        prefix = "[DRY RUN] " if args.dry_run else ""
        verdict = "skipped" if r.get("skipped") else "applied"
        print(f"{prefix}{r['version']:03d} {r['name']}: {verdict} — {r}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
