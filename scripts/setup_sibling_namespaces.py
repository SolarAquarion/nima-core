#!/usr/bin/env python3
"""Configure per-agent NIMA namespaces for sibling agents in OpenClaw.

When you run multiple sibling agents in the same OpenClaw gateway
(your primary bot plus any additional agent ids registered in
``openclaw.json`` under ``agents``), this script:

  1. Discovers the registered sibling agents from `~/.openclaw/openclaw.json`.
  2. Inserts bidirectional `user_groups` grants in `~/.nima/memory/nima.db`
     so retrieval bridges the per-agent pools back to the primary bot.
  3. Prints the exact `userIdByAgent` block to paste into the
     `nima-openclaw-plugin` entry in `~/.openclaw/openclaw.json`.

The plugin patch (`namespaceFromAgent`) is what actually routes writes —
this script just sets up the surrounding config so the patch has
something to do.

The script ships no hardcoded bot names. The primary bot is read from
the ``--primary`` argument (or the ``NIMA_BOT_NAME`` environment
variable as the default), and sibling agent ids are discovered from
the operator's own ``openclaw.json``.

Usage:
    python3 scripts/setup_sibling_namespaces.py                       # interactive ($NIMA_BOT_NAME)
    python3 scripts/setup_sibling_namespaces.py --primary <your-bot>  # non-interactive
    python3 scripts/setup_sibling_namespaces.py --dry-run             # preview only
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import List, Tuple

OPENCLAW_JSON = Path.home() / ".openclaw" / "openclaw.json"
NIMA_DB = Path.home() / ".nima" / "memory" / "nima.db"

# External coding agents that write under their own namespace via dedicated
# hooks rather than through the OpenClaw plugin. Always bridged unless the
# user opts out with `--no-external` or excludes a name with `--exclude`.
_KNOWN_EXTERNAL_AGENTS = ["claude-code"]


def discover_sibling_agents(openclaw_json: Path) -> List[str]:
    """Return the agent ids registered in openclaw.json (excluding 'main')."""
    if not openclaw_json.exists():
        sys.exit(f"openclaw.json not found at {openclaw_json}")
    cfg = json.loads(openclaw_json.read_text())
    agents = cfg.get("agents", {})
    items = []
    for value in agents.values():
        if isinstance(value, list):
            items = value
            break
    if not items:
        return []
    return [a["id"] for a in items if isinstance(a, dict) and "id" in a and a["id"] != "main"]


def build_grants(primary: str, siblings: List[str]) -> List[Tuple[str, str]]:
    """Return (user_id, group_namespace) pairs — bidirectional for each sibling."""
    grants: List[Tuple[str, str]] = []
    for s in siblings:
        grants.append((primary, s))
        grants.append((s, primary))
    return grants


def insert_grants(db_path: Path, grants: List[Tuple[str, str]], dry_run: bool) -> dict:
    """Insert grants idempotently. Returns audit dict."""
    if not db_path.exists():
        sys.exit(f"nima.db not found at {db_path}")
    with sqlite3.connect(db_path, timeout=30.0) as conn:
        existing = {
            (row[0], row[1])
            for row in conn.execute(
                "SELECT user_id, group_namespace FROM user_groups"
            ).fetchall()
        }
        to_add = [g for g in grants if g not in existing]
        if dry_run:
            return {"would_add": len(to_add), "grants": to_add}
        for user_id, group_ns in to_add:
            conn.execute(
                "INSERT OR IGNORE INTO user_groups "
                "(user_id, group_namespace, role, joined_at) "
                "VALUES (?, ?, 'member', datetime('now'))",
                (user_id, group_ns),
            )
        conn.commit()
    return {"added": len(to_add), "grants": to_add}


def render_user_id_by_agent(primary: str, siblings: List[str]) -> str:
    """Render the JSON snippet to paste into openclaw.json."""
    mapping = {"main": primary}
    for s in siblings:
        mapping[s] = s
    # Emit just the inner config keys — operators paste these into the
    # existing nima-openclaw-plugin.config block in openclaw.json. The
    # CLI message and INSTALL.md both target that same paste site, so
    # wrapping in {"nima-openclaw-plugin":{"config":{...}}} would force
    # operators to manually unwrap two levels before pasting.
    block = {
        "userId": primary,
        "userIdByAgent": mapping,
    }
    return json.dumps(block, indent=2)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--primary",
        default=os.environ.get("NIMA_BOT_NAME"),
        help="Primary bot namespace (default: $NIMA_BOT_NAME)",
    )
    parser.add_argument(
        "--openclaw-json", type=Path, default=OPENCLAW_JSON, help="Path to openclaw.json"
    )
    parser.add_argument("--db", type=Path, default=NIMA_DB, help="Path to nima.db")
    parser.add_argument(
        "--dry-run", action="store_true", help="Preview without writing to DB"
    )
    parser.add_argument(
        "--no-external",
        action="store_true",
        help=f"Skip the always-bridged external agents ({', '.join(_KNOWN_EXTERNAL_AGENTS)})",
    )
    parser.add_argument(
        "--extra",
        action="append",
        default=[],
        metavar="AGENT_ID",
        help="Add an extra external agent id to bridge (repeatable, e.g. --extra opencode --extra cursor)",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="AGENT_ID",
        help="Exclude an agent id from bridging (repeatable)",
    )
    args = parser.parse_args()

    if not args.primary:
        sys.exit("--primary required (or set NIMA_BOT_NAME)")

    sibling_agents = discover_sibling_agents(args.openclaw_json)
    external_agents = [] if args.no_external else list(_KNOWN_EXTERNAL_AGENTS)
    external_agents.extend(args.extra)
    excluded = set(args.exclude) | {args.primary}
    siblings = [s for s in (sibling_agents + external_agents) if s not in excluded]
    # De-dupe while preserving order so the printed snippet is deterministic.
    seen: set[str] = set()
    siblings = [s for s in siblings if not (s in seen or seen.add(s))]

    if not siblings:
        print("No sibling or external agents found to bridge.")
        return 0

    print(f"Primary bot:     {args.primary}")
    print(f"OpenClaw siblings: {', '.join(sibling_agents) or '(none)'}")
    print(f"External agents:   {', '.join(external_agents) or '(none)'}")
    print(f"Bridging set:    {', '.join(siblings)}")
    print()

    grants = build_grants(args.primary, siblings)
    audit = insert_grants(args.db, grants, args.dry_run)

    if args.dry_run:
        print(f"[DRY RUN] Would add {audit['would_add']} user_groups rows:")
    else:
        print(f"Added {audit['added']} user_groups rows (idempotent — existing rows skipped):")
    for u, g in audit["grants"]:
        print(f"  {u:12s} → {g}")

    # The userIdByAgent map only routes OpenClaw plugin writes — external
    # agents (claude-code) write through their own dedicated hooks under
    # their own namespace already, so they don't appear in the map. They
    # only need the user_groups grants (added above) to be retrieved.
    plugin_routed_siblings = [s for s in sibling_agents if s not in excluded]
    if plugin_routed_siblings:
        print()
        print("Paste this into the `nima-openclaw-plugin.config` block of openclaw.json:")
        print()
        print(render_user_id_by_agent(args.primary, plugin_routed_siblings))
        print()
        print("Then restart the gateway:  openclaw gateway restart")
    else:
        print()
        print("No OpenClaw sibling agents — `userIdByAgent` plugin config not needed.")
        print("External agent grants are sufficient.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
