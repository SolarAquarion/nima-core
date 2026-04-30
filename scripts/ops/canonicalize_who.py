#!/usr/bin/env python3
"""One-shot backfill: canonicalize the `memory_nodes.who` column.

After PR #355 the openclaw plugin stamps a stable `who` on every memory
(slot name for subagents, bot name for main, canonical human name for
user turns). This script normalizes the historical data that pre-dates
that fix:

  * Multiple casings of the same human/bot name → one canonical form
  * `who="self"` / `who="user"` / `who="unknown"` placeholders → the
    real author inferred from session_key + role/layer context
  * Federated rows with empty `who` are NOT modified by this script —
    they need a hub-side fix (separate PR), not local guessing.

Usage:
    # Show what would change, write nothing:
    python3 scripts/ops/canonicalize_who.py --dry-run

    # Apply changes (creates a backup first):
    python3 scripts/ops/canonicalize_who.py --apply

    # Apply without prompt (CI / scripted):
    python3 scripts/ops/canonicalize_who.py --apply --yes

    # Skip the snapshot backup (NOT recommended):
    python3 scripts/ops/canonicalize_who.py --apply --no-backup

Defaults are read from ~/.nima/.env:
    NIMA_BOT_NAME      — canonical bot identity (e.g. "lilu")
    NIMA_HUMAN_WHO     — canonical human identity (e.g. "david")
    NIMA_CLAUDE_CODE_HUMAN_WHO — backwards-compat alias for NIMA_HUMAN_WHO

Pass --bot / --human to override.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Tuple

from nima_core.config import NIMA_DB_PATH
from nima_core.storage.open import open_nima_db, writer_lock


# ---------------------------------------------------------------------------
# Canonicalization rules
# ---------------------------------------------------------------------------

# Casing/synonym buckets for the human user. Filled in at runtime from env.
# These are pure equality matches against the existing `who` value.
HUMAN_ALIASES_DEFAULT: Tuple[str, ...] = (
    "user", "User", "USER",
    "unknown", "Unknown",
    # Add the human's display-name variants at runtime via --human.
)

# Casing/synonym buckets for the bot itself. Same shape as HUMAN_ALIASES_DEFAULT.
BOT_ALIASES_DEFAULT: Tuple[str, ...] = (
    "self", "Self", "SELF",
    "assistant", "Assistant",
)

# Subagent slot → canonical name map. Key is the agent slot extracted from
# session_key like `agent:<slot>:`; value is the canonical `who` string.
# Values are lowercase by convention.
SLOT_TO_WHO: Dict[str, str] = {
    "korben": "korben",
    "ruby":   "ruby",
    "diva":   "diva",
    "vito":   "vito",
}


@dataclass
class Plan:
    """A single UPDATE statement with its expected row count."""
    label: str
    sql: str
    params: Tuple
    rows: int


# ---------------------------------------------------------------------------
# Plan-building helpers
# ---------------------------------------------------------------------------

def _count(conn, where: str, params: Tuple) -> int:
    """Run a COUNT against memory_nodes with the given WHERE.

    The `where` argument is a SQL fragment built from constants in
    this module (HUMAN_ALIASES_DEFAULT / BOT_ALIASES_DEFAULT / SLOT_TO_WHO),
    never from user input — values flow through `params` as bound
    placeholders. The f-string here is structural composition, not
    string concatenation of untrusted data, hence the noqa.
    """
    row = conn.execute(
        f"SELECT COUNT(*) FROM memory_nodes WHERE {where}",  # noqa: S608
        params,
    ).fetchone()
    return int(row[0] or 0)


def build_plan(conn, *, bot: str, human: str) -> List[Plan]:
    """Build the ordered list of UPDATEs we'd run.

    Order matters:
    1. First map subagent slots from session_key — that catches "self"
       rows that should be "korben"/"ruby" before the generic
       self-→-bot rule.
    2. Then bot aliases ("self", etc.) → bot.
    3. Finally human aliases (User/user/unknown) → human.

    Each step is a Plan entry; we count rows BEFORE so the dry-run
    output is meaningful.
    """
    plans: List[Plan] = []

    # 1. Subagent slot attribution (assistant turns only — user turns
    #    in a subagent session belong to the human, not the slot).
    #
    # The IN-list covers three legacy shapes:
    #   - Generic placeholders: self/Self/SELF, assistant/Assistant,
    #     agent/Agent, empty string.
    #   - The parent bot's name (`bot` and its case variants). Before
    #     resolveAuthorId() learned slot resolution, subagent assistant
    #     turns fell back to `cfg.agentId`, so a slot:korben session
    #     could land with who="lilu" instead of who="korben". Including
    #     the bot here lets the backfill repair those rows; the
    #     session_key + assistant-layer guard means we only rewrite
    #     subagent output, never legitimate parent-bot rows.
    #   - NULL is handled by the leading `who IS NULL` clause.
    bot_variants = []
    if bot:
        for v in (bot, bot.capitalize(), bot.upper(), bot.lower()):
            if v not in bot_variants:
                bot_variants.append(v)
    placeholder_aliases = (
        "self", "Self", "SELF",
        "assistant", "Assistant",
        "agent", "Agent", "",
        *bot_variants,
    )
    placeholder_ph = ",".join(["?"] * len(placeholder_aliases))
    layer_aliases = ("output", "contemplation", "semantic")
    layer_ph = ",".join(["?"] * len(layer_aliases))
    for slot, canonical in SLOT_TO_WHO.items():
        where = (
            "session_key LIKE ? "
            f"AND (who IS NULL OR who IN ({placeholder_ph})) "
            # Layer hints: assistant content lands as "output" or
            # "contemplation"; user content as "input". We only
            # rewrite the assistant side here.
            f"AND layer IN ({layer_ph})"
        )
        params = (
            f"agent:{slot}:%",
            *placeholder_aliases,
            *layer_aliases,
        )
        rows = _count(conn, where, params)
        if rows == 0:
            continue
        sql = f"UPDATE memory_nodes SET who = ? WHERE {where}"  # noqa: S608
        plans.append(Plan(
            label=f"slot:{slot} → who={canonical!r}",
            sql=sql,
            params=(canonical, *params),
            rows=rows,
        ))

    # 2. Bot aliases ("self") → bot. AFTER subagent slot rewrites so
    #    those don't also get caught here.
    bot_aliases = list(BOT_ALIASES_DEFAULT)
    placeholders = ",".join(["?"] * len(bot_aliases))
    where = f"who IN ({placeholders})"
    rows = _count(conn, where, tuple(bot_aliases))
    if rows:
        sql = f"UPDATE memory_nodes SET who = ? WHERE {where}"  # noqa: S608
        plans.append(Plan(
            label=f"bot aliases ({', '.join(bot_aliases)}) → who={bot!r}",
            sql=sql,
            params=(bot, *bot_aliases),
            rows=rows,
        ))

    # 3. Human aliases (case variants + caller-supplied extras) → human.
    # Surname variants are NOT auto-generated — that would be operator-
    # specific and brittle. Operators with display-name forms like
    # "David Dorta" should pass them via --extra-human-alias (or set
    # NIMA_HUMAN_ALIASES as a comma-separated list).
    human_aliases = list(HUMAN_ALIASES_DEFAULT)
    if human:
        human_aliases.extend([
            human,
            human.capitalize(),
            human.upper(),
            human.lower(),
        ])
        # Dedup while preserving order
        seen = set()
        human_aliases = [
            x for x in human_aliases if not (x in seen or seen.add(x))
        ]
    placeholders = ",".join(["?"] * len(human_aliases))
    where = f"who IN ({placeholders})"
    rows = _count(conn, where, tuple(human_aliases))
    if rows:
        sql = f"UPDATE memory_nodes SET who = ? WHERE {where}"  # noqa: S608
        plans.append(Plan(
            label=f"human aliases ({len(human_aliases)} forms) → who={human!r}",
            sql=sql,
            params=(human, *human_aliases),
            rows=rows,
        ))

    return plans


# ---------------------------------------------------------------------------
# Snapshot backup
# ---------------------------------------------------------------------------

def take_snapshot(db_path: Path) -> Path:
    """Copy the DB file + WAL + SHM to timestamped siblings.

    MUST be called while the script holds an open `BEGIN IMMEDIATE`
    transaction on the live DB. With that write lock held, no other
    process — gateway, ops scripts, cron — can mutate the .db or WAL
    until we commit, so the three files copied here are self-consistent
    snapshots of the exact state we're about to mutate.

    Without that ordering, a gateway write could land between the .db
    and -wal copies and the backup would be useless for rollback.

    We deliberately don't use sqlite3.Connection.backup() here: it
    needs to read from the source connection, but that connection is
    inside BEGIN IMMEDIATE for the apply phase, so the backup call
    deadlocks against its own writer lock. A plain file copy under
    a held write lock is read-consistent without that contention.
    """
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = db_path.with_name(f"{db_path.name}.bak.who-canonicalize-{stamp}")
    shutil.copy2(db_path, backup)
    # WAL + SHM siblings, if present, also need to be in the backup —
    # the WAL contains uncheckpointed pages.
    for suffix in ("-wal", "-shm"):
        sib = db_path.with_name(db_path.name + suffix)
        if sib.exists():
            shutil.copy2(sib, backup.with_name(backup.name + suffix))
    return backup


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _resolve_default(name: str, env_keys: List[str], default: str = "") -> str:
    """First env value found wins; fall back to default.

    Honors $NIMA_HOME for the dotenv-file fallback so the same script
    works against a non-default install (CI fixtures, multi-instance
    deployments, etc.). Reading ``~/.nima/.env`` unconditionally would
    canonicalize the right DB with the wrong-instance bot/human names.
    """
    for key in env_keys:
        v = os.environ.get(key)
        if v:
            return v.strip()
    # Use $NIMA_HOME if set, otherwise the canonical ~/.nima — same
    # resolution rule the rest of nima_core uses, so a single place.
    nima_home = Path(
        os.environ.get("NIMA_HOME") or (Path.home() / ".nima")
    ).expanduser()
    env_file = nima_home / ".env"
    if env_file.exists():
        try:
            for line in env_file.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                if k.strip() in env_keys and v.strip():
                    return v.strip().strip("'\"")
        except OSError:
            pass
    return default


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="canonicalize_who",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--bot",
        default=None,
        help="Canonical bot name (default: $NIMA_BOT_NAME)",
    )
    parser.add_argument(
        "--human",
        default=None,
        help="Canonical human name (default: $NIMA_HUMAN_WHO or $NIMA_CLAUDE_CODE_HUMAN_WHO)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Plan and report; write nothing.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply the plan. Mutually exclusive with --dry-run.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip the interactive confirmation prompt.",
    )
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Skip the snapshot backup before applying. NOT recommended.",
    )
    args = parser.parse_args(argv)

    if args.dry_run == args.apply:
        print("ERROR: pass exactly one of --dry-run or --apply", file=sys.stderr)
        return 2

    bot = args.bot or _resolve_default("NIMA_BOT_NAME", ["NIMA_BOT_NAME"], "")
    human = args.human or _resolve_default(
        "NIMA_HUMAN_WHO",
        ["NIMA_HUMAN_WHO", "NIMA_CLAUDE_CODE_HUMAN_WHO"],
        "",
    )
    if not bot:
        print("ERROR: NIMA_BOT_NAME not set and --bot not given", file=sys.stderr)
        return 2
    if not human:
        print("ERROR: human canonical name not set; pass --human or set NIMA_HUMAN_WHO", file=sys.stderr)
        return 2

    db_path = Path(NIMA_DB_PATH).expanduser()
    if not db_path.exists():
        print(f"ERROR: nima.db not found at {db_path}", file=sys.stderr)
        return 2

    print(f"DB:    {db_path}")
    print(f"bot:   {bot!r}")
    print(f"human: {human!r}")
    print()

    # Build the plan against a read-only connection.
    with open_nima_db(readonly=True) as conn:
        plans = build_plan(conn, bot=bot, human=human)

    if not plans:
        print("Nothing to do — no rows match any canonicalization rule.")
        return 0

    total = sum(p.rows for p in plans)
    print(f"Plan ({total} row(s) total):")
    for p in plans:
        print(f"  {p.rows:>6}  {p.label}")
    print()

    if args.dry_run:
        print("DRY-RUN — no changes written. Re-run with --apply to proceed.")
        return 0

    # --apply path
    if not args.yes:
        try:
            ans = input("Apply these changes? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            print("Aborted.")
            return 1
        if ans != "y":
            print("Aborted.")
            return 1

    # Lock + transaction ordering matters here:
    #   1. writer_lock — advisory cross-tool flock. Stops other batch
    #      tools (other ops scripts) from racing us, but does NOT stop
    #      the gateway, which uses SQLite's own writer lock separately.
    #   2. BEGIN IMMEDIATE on `conn` — claims SQLite's RESERVED lock.
    #      Now neither the gateway nor any other writer can start a
    #      transaction until we commit.
    #   3. take_snapshot via conn.backup() — runs INSIDE the held write
    #      transaction so the backup is a true point-in-time of the
    #      pre-mutation state, including unmerged WAL pages. A plain
    #      file copy (even with WAL/SHM) would race the gateway in
    #      step 2's window if we did it before BEGIN IMMEDIATE.
    #   4. Apply UPDATEs and commit.
    with writer_lock(timeout=60.0), open_nima_db() as conn:
        try:
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            if not args.no_backup:
                backup = take_snapshot(db_path)
                print(f"Snapshot: {backup}")
            for p in plans:
                cursor.execute(p.sql, p.params)
                affected = cursor.rowcount
                print(f"  ✓  {affected:>6} rows updated  {p.label}")
            conn.commit()
        except Exception as exc:
            conn.rollback()
            print(f"ERROR: rolled back: {exc}", file=sys.stderr)
            return 1

    print()
    print("Canonicalization complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
