"""CLI entry point for nima_core.precognition package.

Usage:
    python -m nima_core.precognition mine
    python -m nima_core.precognition status
    python -m nima_core.precognition cleanup
"""

import json
import logging
import sqlite3
import sys

from . import NimaPrecognition

logging.basicConfig(level=logging.WARNING)

cmd = sys.argv[1] if len(sys.argv) > 1 else "mine"
pc = NimaPrecognition()

if cmd == "mine":
    result = pc.run_mining_cycle()
    print(json.dumps(result, indent=2))
elif cmd == "status":
    readiness = pc.assess_readiness()
    try:
        with sqlite3.connect(str(pc.precog_db_path)) as conn:
            conn.row_factory = sqlite3.Row
            total = conn.execute("SELECT COUNT(*) FROM precognitions").fetchone()[0]
            active = conn.execute(
                "SELECT COUNT(*) FROM precognitions WHERE status IN ('active','pending')"
            ).fetchone()[0]
    except sqlite3.Error as e:
        logging.getLogger(__name__).debug("Precognitions query failed: %s", e)
        total = active = 0
    print(
        f"Precognitions: {total} total, {active} active/pending | "
        f"readiness: {readiness.get('reason')} | "
        f"recent memories: {readiness.get('memory_count', 0)}"
    )
    try:
        with sqlite3.connect(str(pc.precog_db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT what, confidence, status FROM precognitions ORDER BY rowid DESC LIMIT 5"
            ).fetchall()
            for r in rows:
                print(f"  [{r[2]}] {r[0][:70]} ({r[1]:.0%})")
    except sqlite3.Error:
        pass
elif cmd == "cleanup":
    n = pc.cleanup_expired()
    print(f"Expired {n} precognitions.")
else:
    print("Usage: python3 -m nima_core.precognition [mine|status|cleanup]")
    sys.exit(1)
