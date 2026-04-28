"""CLI entry point for nima_core.precognition package.

Usage:
    python -m nima_core.precognition scan      # run retrospective scan
    python -m nima_core.precognition status    # show current follow-up items
    python -m nima_core.precognition briefing  # show session briefing string
"""
import json
import logging
import sys
from pathlib import Path

from . import NimaPrecognition
from .context_generator import get_session_briefing
from .storage import FollowUpStore
from nima_core.config import NIMA_DB_PATH

logging.basicConfig(level=logging.WARNING)

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "scan"
    db_path = Path(NIMA_DB_PATH).expanduser()

    if cmd in ("scan", "mine"):
        pc = NimaPrecognition()
        result = pc.run_mining_cycle()
        print(json.dumps(result, indent=2))

    elif cmd == "status":
        store = FollowUpStore(db_path)
        items = store.query_active(max_age_days=14, limit=5)
        if not items:
            print("No active follow-up items.")
        else:
            print(f"{len(items)} active follow-up item(s):")
            for item in items:
                print(f"  [{item['type']}] {item['subject']} (urgency={item['urgency']:.2f})")
                print(f"    → {item['summary']}")

    elif cmd == "briefing":
        store = FollowUpStore(db_path)
        briefing = get_session_briefing(store)
        print(briefing or "No follow-up items to surface.")

    else:
        print("Usage: python3 -m nima_core.precognition [scan|status|briefing]")
        sys.exit(1)
