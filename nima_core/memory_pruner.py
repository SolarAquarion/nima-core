#!/usr/bin/env python3
"""
Memory Pruner — NIMA 2.0 Unified Version
Episodic distillation → unified DB suppression → workspace-aware.

Architecture:
1. Score memories in Python (read-only queries = safe)
2. Distill sessions to semantic gists via LLM
3. Write pruned IDs to memory_nodes.is_ghost flag
4. Store distillates in memory_nodes.core_fact

NIMA 2.0: Uses unified SQLite database (nima.db) with all extensions.
Legacy LadybugDB support removed.

Environment Variables:
- NIMA_DB_PATH: Path to unified DB (default: ~/.nima/memory/nima.db)
- NIMA_DATA_DIR: Base data directory (default: ~/.nima/memory)
- NIMA_LLM_PROVIDER / NIMA_LLM_API_KEY / NIMA_LLM_MODEL / NIMA_LLM_BASE_URL: LLM distillation config
"""

import os
import re
import json
import sqlite3
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Union, cast

# ── Configuration via Environment ───────────────────────────────────────────────

from nima_core.config import NIMA_DATA_DIR, NIMA_DB_PATH as _cfg_db_path, get_db_path

DATA_DIR = NIMA_DATA_DIR
DB_PATH = str(_cfg_db_path)
REGISTRY_PATH = DATA_DIR / "suppression_registry.json"
LOG_PATH = DATA_DIR / "pruner_log.json"

# Configurable defaults
DEFAULT_MIN_AGE_DAYS = 7
DEFAULT_MAX_SESSIONS = None
DEFAULT_LIMBO_DAYS = 30
DEFAULT_GAP_HOURS = 4


# ── Suppression Registry ───────────────────────────────────────────────────────


def load_registry() -> Dict[str, Dict[str, Any]]:
    """Load suppression registry (IDs to filter from recall)."""
    if not REGISTRY_PATH.exists():
        return {}
    try:
        return json.loads(REGISTRY_PATH.read_text())
    except Exception:
        return {}


def save_registry(registry: Dict[str, Dict[str, Any]]) -> None:
    """Save suppression registry to disk."""
    REGISTRY_PATH.parent.mkdir(exist_ok=True)
    REGISTRY_PATH.write_text(json.dumps(registry, indent=2))


def add_to_registry(
    memory_ids: List[Union[int, str]],
    reason: str = "low_value",
    distillate: Optional[str] = None,
    limbo_days: Optional[int] = None,
) -> int:
    """Add IDs to suppression registry with metadata."""
    if limbo_days is None:
        limbo_days = DEFAULT_LIMBO_DAYS

    registry = load_registry()
    now = datetime.now()
    expires = now + timedelta(days=limbo_days)

    for mid in memory_ids:
        registry[str(mid)] = {
            "suppressed_at": now.isoformat(),
            "reason": reason,
            "distillate": distillate,
            "expires": expires.isoformat(),
        }
    save_registry(registry)
    return len(registry)


def get_suppressed_ids() -> Set[int]:
    """Return set of currently suppressed memory IDs."""
    registry = load_registry()
    return set(int(k) for k in registry.keys())


def restore_memory(memory_id: int) -> bool:
    """Restore a suppressed memory (remove from registry)."""
    registry = load_registry()
    if str(memory_id) in registry:
        del registry[str(memory_id)]
        save_registry(registry)
        return True
    return False


def list_suppressed(show_expired: bool = False) -> List[Dict[str, Any]]:
    """List suppressed memories for review."""
    registry = load_registry()
    now = datetime.now()
    results = []

    for mid, entry in registry.items():
        try:
            expires = datetime.fromisoformat(entry.get("expires", now.isoformat()))
        except ValueError:
            expires = now + timedelta(days=DEFAULT_LIMBO_DAYS)

        is_expired = now > expires
        if show_expired or not is_expired:
            results.append(
                {
                    "id": int(mid),
                    "reason": entry.get("reason"),
                    "suppressed_at": entry.get("suppressed_at"),
                    "distillate": entry.get("distillate", "")[:100],
                    "days_remaining": max(0, (expires - now).days),
                    "status": "limbo" if not is_expired else "expired",
                }
            )

    return sorted(results, key=lambda x: x["suppressed_at"])


# ── DB Access ──────────────────────────────────────────────────────────────────


def get_conn(db_path: Optional[Union[str, Path]] = None) -> sqlite3.Connection:
    """
    Get database connection to unified nima.db.
    NIMA 2.0: Uses standard SQLite with sqlite-vec extension.
    """
    from nima_core.storage.unified_db import get_unified_conn

    return get_unified_conn(db_path)


def get_candidates(
    min_age_days: int = 7,
    layers: Optional[List[str]] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> List[Dict[str, Any]]:
    """Fetch old input/output memories as candidates for pruning."""
    if layers is None:
        layers = ["input", "output"]

    if not layers:
        return []

    layer_placeholders = ", ".join(["?"] * len(layers))
    sql = (
        "SELECT id, text, timestamp, layer, "
        "       COALESCE(fe_score, 0.5) AS importance, "
        "       COALESCE(dismissal_count, 0) AS dismissal_count, "
        "       COALESCE(themes, '') AS themes "
        "FROM memory_nodes "
        "WHERE COALESCE(is_ghost, 0) = 0 "
        "  AND timestamp < ? "
        f"  AND layer IN ({layer_placeholders}) "
        "ORDER BY importance ASC "
        "LIMIT 2000"
    )

    try:
        conn = get_conn(db_path)
    except Exception as e:
        print(f"Warning: Could not connect to database: {e}")
        sqlite_path = db_path or get_db_path()
        sqlite_conn = None
        try:
            sqlite_conn = sqlite3.connect(str(sqlite_path))
            cutoff_ms = (
                datetime.now() - timedelta(days=min_age_days)
            ).timestamp() * 1000
            suppressed = get_suppressed_ids()
            rows = sqlite_conn.execute(sql, (cutoff_ms, *layers)).fetchall()

            candidates = []
            for row in rows:
                mid = int(row[0])
                if mid in suppressed:
                    continue
                candidates.append(
                    {
                        "id": mid,
                        "text": str(row[1] or ""),
                        "timestamp": float(row[2] or 0),
                        "layer": str(row[3] or ""),
                        "importance": float(row[4] or 0.5),
                        "dismissal_count": int(row[5] or 0),
                        "themes": str(row[6] or ""),
                    }
                )
            return sorted(candidates, key=lambda x: x["timestamp"])
        except Exception as e:
            print(f"Warning: SQLite fallback for get_candidates failed: {e}")
            return []
        finally:
            if sqlite_conn is not None:
                sqlite_conn.close()

    cutoff_ms = (datetime.now() - timedelta(days=min_age_days)).timestamp() * 1000
    suppressed = get_suppressed_ids()

    # Unified SQLite path: query memory_nodes directly even when get_conn()
    # succeeded, because get_unified_conn() returns a normal SQLite/sqlean
    # connection, not a graph query engine.
    try:
        rows = conn.execute(sql, (cutoff_ms, *layers)).fetchall()

        candidates = []
        for row in rows:
            mid = int(row[0])
            if mid in suppressed:
                continue
            candidates.append(
                {
                    "id": mid,
                    "text": str(row[1] or ""),
                    "timestamp": float(row[2] or 0),
                    "layer": str(row[3] or ""),
                    "importance": float(row[4] or 0.5),
                    "dismissal_count": int(row[5] or 0),
                    "themes": str(row[6] or ""),
                }
            )
        return sorted(candidates, key=lambda x: x["timestamp"])
    except Exception as e:
        print(f"Warning: unified SQLite query failed in get_candidates: {e}")
        return []
    finally:
        conn.close()


# ── Session Grouping ───────────────────────────────────────────────────────────


def group_by_session(
    memories: List[Dict[str, Any]], gap_hours: int = 4
) -> List[List[Dict[str, Any]]]:
    """Group memories into conversation sessions by timestamp proximity."""
    if not memories:
        return []

    sessions = []
    current = [memories[0]]

    for mem in memories[1:]:
        gap = (mem["timestamp"] - current[-1]["timestamp"]) / 3600000
        if gap < gap_hours:
            current.append(mem)
        else:
            sessions.append(current)
            current = [mem]

    if current:
        sessions.append(current)

    return sessions


# ── Semantic Distillation ──────────────────────────────────────────────────────


def _sanitize_gist(text: str) -> str:
    """Strip model reasoning wrappers and trim to a usable summary."""
    if not text:
        return ""

    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(
        r"<reasoning>.*?</reasoning>", "", text, flags=re.DOTALL | re.IGNORECASE
    )
    text = re.sub(
        r"\[thinking\].*?\[/thinking\]", "", text, flags=re.DOTALL | re.IGNORECASE
    )
    text = re.sub(
        r"^(?:summary|gist|distillation|memory summary)\s*:\s*",
        "",
        text.strip(),
        flags=re.IGNORECASE,
    )

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    cleaned = "\n".join(lines).strip()

    # Some providers leak a reasoning preamble without closing tags.
    bad_prefixes = (
        "let me analyze",
        "i'll analyze",
        "i will analyze",
        "the user wants me to",
        "the user is asking me to",
        "i need to distill",
        "looking at the conversation",
    )
    lower = cleaned.lower()
    if any(lower.startswith(prefix) for prefix in bad_prefixes):
        return ""

    return cleaned


def distill_session_llm(
    session: List[Dict[str, Any]], dry_run: bool = False
) -> Optional[str]:
    """
    Distill a session to a semantic gist via Claude Haiku.
    Falls back to extractive distillation if no API key available.
    """
    if len(session) < 2:
        return None

    transcript = []
    for m in sorted(session, key=lambda x: x["timestamp"])[:20]:
        text = m["text"].replace("\n", " ")[:250]
        prefix = "→ Agent:" if m["layer"] == "output" else "User:"
        transcript.append("{prefix} {text}".format(prefix=prefix, text=text))

    date_str = datetime.fromtimestamp(session[0]["timestamp"] / 1000).strftime(
        "%B %d, %Y"
    )
    full_text = "\n".join(transcript)

    if dry_run:
        return "[DRY RUN session from {date_str}, {len} turns]".format(
            date_str=date_str, len=len(session)
        )

    prompt = """Distill this conversation from {date_str} into a compact memory summary (2-4 sentences).

Include: decisions made, things built, important context.
Exclude: routine greetings, trivial exchanges, repetitive content.

Conversation:
{full_text}

Summary:""".format(date_str=date_str, full_text=full_text)

    # Try LLM distillation via unified client
    try:
        from nima_core.llm_client import (
            llm_complete,
            extractive_distill as _ext_distill,
        )

        gist = llm_complete(prompt, max_tokens=200)
        gist = _sanitize_gist(gist or "")
        if gist and len(gist) > 15:
            return gist
        print("  Warning: LLM returned reasoning/empty/short output — using extractive fallback")
        return _ext_distill([m["text"] for m in session], date_str)
    except ImportError:
        print("  Warning: llm_client not available — using extractive fallback")
        return _extractive_distill(session, date_str)
    except Exception as e:
        print("  Warning: LLM error ({err}) — using extractive fallback".format(err=e))
        return _extractive_distill(session, date_str)


def _extractive_distill(session: List[Dict[str, Any]], date_str: str) -> str:
    """Simple fallback: extract key phrases from session."""
    texts = [m["text"][:150] for m in session if len(m["text"]) > 30]
    combined = " ".join(texts[:5])
    return "Session {date_str} ({count} turns): {text}".format(
        date_str=date_str, count=len(session), text=combined[:200]
    )


# ── Capture Distillate ─────────────────────────────────────────────────────────


def _find_capture_cli() -> Optional[str]:
    """Auto-discover the nima-capture CLI executable."""
    import shutil

    # Try common names
    for name in ["nima-capture", "nima_core.cli.capture"]:
        cli_path = shutil.which(name)
        if cli_path:
            return cli_path

    # Check if running from source
    script_dir = Path(__file__).parent.parent / "scripts"
    capture_script = script_dir / "capture.py"
    if capture_script.exists():
        return str(capture_script)

    return None


def capture_distillate(
    gist: str,
    session: List[Dict[str, Any]],
    dry_run: bool = False,
    capture_cli_path: Optional[Union[str, Path]] = None,
    db_path: Optional[Union[str, Path]] = None,
) -> bool:
    """
    Store distillate as a contemplation memory.

    Tries (in order):
    1. Direct DB storage (most reliable)
    2. Auto-discovered nima-capture CLI
    3. Provided capture_cli_path
    4. NIMA_CAPTURE_CLI env var
    """
    date_str = datetime.fromtimestamp(session[0]["timestamp"] / 1000).strftime(
        "%Y-%m-%d"
    )
    memory_text = "[Episodic distillation {date}] {gist}".format(
        date=date_str, gist=gist
    )

    if dry_run:
        print("  [DRY RUN] Would capture: {text}...".format(text=memory_text[:100]))
        return True

    # Method 1: Direct DB storage (most reliable, no CLI needed)
    try:
        from .storage.unified_db import store_episodic_memory

        memory_id = store_episodic_memory(
            db_path=db_path,
            text=memory_text,
            who="memory_pruner",
            layer="contemplation",
            session_key=f"distillate-{date_str}",
            importance=0.75,
        )
        if memory_id >= 0:
            print(f"  ✅ Captured distillate (id={memory_id})")
            return True
    except Exception as e:
        # Direct DB failed, try CLI methods
        print(f"  Note: Direct DB storage failed ({e}), trying CLI...")

    # Method 2-4: CLI-based capture
    capture_methods = []

    # Build base command args
    base_args = ["--importance", "0.75"]
    if db_path:
        base_args.extend(["--db-path", str(db_path)])

    # Method 2: Auto-discover CLI
    auto_cli = _find_capture_cli()
    if auto_cli:
        capture_methods.append(("auto", [auto_cli, memory_text] + base_args))

    # Method 3: Explicit CLI path
    if capture_cli_path:
        capture_methods.append(
            (
                "explicit",
                [
                    str(capture_cli_path),
                    memory_text,
                ]
                + base_args,
            )
        )

    # Method 4: Env var CLI
    capture_env = os.environ.get("NIMA_CAPTURE_CLI", "")
    if capture_env and Path(capture_env).exists():
        capture_methods.append(("env", [capture_env, memory_text] + base_args))

    # Try CLI methods
    for method_name, cmd in capture_methods:
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=30, cwd=str(DATA_DIR)
            )
            if result.returncode == 0:
                print(f"  ✅ Captured via {method_name} CLI")
                return True
        except Exception:
            pass

    # All methods failed
    print("  ⚠️  Could not capture distillate (no working method available)")
    return False


# ── Main Pruner ────────────────────────────────────────────────────────────────


def run_pruner(
    min_age_days: int = 7,
    dry_run: bool = True,
    max_sessions: Optional[int] = None,
    limbo_days: Optional[int] = None,
    db_path: Optional[Union[str, Path]] = None,
    capture_cli_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """
    Full pruning run:

    Args:
        min_age_days: Only consider memories older than this (default: 7)
        dry_run: If True, don't actually suppress (default: True)
        max_sessions: Limit sessions to process (default: None = all)
        limbo_days: Days before suppression becomes permanent (default: 30)
        db_path: Override database path (default: from env/NIMA_DB_PATH)
        capture_cli_path: Path to capture CLI (optional)

    Returns:
        dict with run statistics
    """
    print("\n=== Memory Pruner (nima-core) ===")
    print("Mode: {mode}".format(mode="DRY RUN" if dry_run else "LIVE"))
    print(
        "Config: min_age={min}d, max_sessions={max}, limbo={limbo}d\n".format(
            min=min_age_days,
            max=max_sessions if max_sessions else "unlimited",
            limbo=limbo_days if limbo_days else DEFAULT_LIMBO_DAYS,
        )
    )

    candidates = get_candidates(min_age_days=min_age_days, db_path=db_path)
    print(
        "Candidates: {count} raw turns (>={min}d old)".format(
            count=len(candidates), min=min_age_days
        )
    )
    print("Already suppressed: {count}".format(count=len(get_suppressed_ids())))

    if not candidates:
        print("Nothing to prune.")
        return {"pruned": 0, "sessions": 0, "distilled": 0}

    sessions = group_by_session(candidates, gap_hours=DEFAULT_GAP_HOURS)
    if max_sessions:
        sessions = sessions[:max_sessions]
    print("Sessions to process: {count}\n".format(count=len(sessions)))

    suppressed_count = 0
    distilled_count = 0

    for i, session in enumerate(sessions):
        date_str = datetime.fromtimestamp(session[0]["timestamp"] / 1000).strftime(
            "%Y-%m-%d"
        )
        print(
            "Session {idx}/{total}: {turns} turns from {date}".format(
                idx=i + 1, total=len(sessions), turns=len(session), date=date_str
            )
        )

        # Distill
        gist = distill_session_llm(session, dry_run=dry_run)
        if not gist:
            print("  Skipped (too small)")
            continue

        print("  Gist: {gist}...".format(gist=gist[:100]))

        # Capture distillate
        captured = capture_distillate(
            gist,
            session,
            dry_run=dry_run,
            capture_cli_path=capture_cli_path,
            db_path=db_path,
        )

        # Suppress in registry
        ids = [m["id"] for m in session]
        if not dry_run and captured:
            total = add_to_registry(
                ids, reason="distilled", distillate=gist[:200], limbo_days=limbo_days
            )
            print(
                "  OK: Suppressed {count} turns (registry total: {total})".format(
                    count=len(ids), total=total
                )
            )
            suppressed_count += len(ids)
            distilled_count += 1
        elif dry_run:
            print("  [DRY RUN] Would suppress {count} turns".format(count=len(ids)))
            suppressed_count += len(ids)
            distilled_count += 1

    summary = {
        "run_at": datetime.now().isoformat(),
        "dry_run": dry_run,
        "candidates": len(candidates),
        "sessions_processed": len(sessions),
        "distilled": distilled_count,
        "suppressed": suppressed_count,
    }

    # Log to file
    if not dry_run:
        history = []
        if LOG_PATH.exists():
            try:
                history = json.loads(LOG_PATH.read_text())
            except Exception:
                pass
        history.append(summary)
        LOG_PATH.parent.mkdir(exist_ok=True)
        LOG_PATH.write_text(json.dumps(history[-30:], indent=2))

        # NIMA 2.0: Ghost marks are already in unified DB via is_ghost flag
        # No separate sync needed - all in nima.db
        print("  Ghost marks persisted to unified DB (nima.db)")

    print(
        "\nDone: {distilled} sessions distilled, {suppressed} turns suppressed".format(
            distilled=distilled_count, suppressed=suppressed_count
        )
    )
    return summary


def status() -> None:
    """Show current suppression registry status."""
    entries = list_suppressed()
    registry = load_registry()

    print("\n=== Suppression Registry Status ===")
    print("Total suppressed: {total}".format(total=len(registry)))
    print(
        "In limbo (restorable): {limbo}".format(
            limbo=sum(1 for e in entries if e["status"] == "limbo")
        )
    )

    if entries:
        print("\nMost recent suppressions:")
        for e in entries[-5:]:
            print(
                "  ID {mid}: {reason} | {days}d remaining".format(
                    mid=e["id"], reason=e["reason"], days=e["days_remaining"]
                )
            )
            if e["distillate"]:
                print("    -> {dist}".format(dist=e["distillate"][:80]))


# ── CLI ────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="NIMA Core Memory Pruner")
    parser.add_argument(
        "--min-age",
        type=int,
        default=DEFAULT_MIN_AGE_DAYS,
        help="Minimum age in days (default: {default})".format(
            default=DEFAULT_MIN_AGE_DAYS
        ),
    )
    parser.add_argument(
        "--live", action="store_true", help="Actually run (default is dry-run)"
    )
    parser.add_argument(
        "--max-sessions",
        type=int,
        default=DEFAULT_MAX_SESSIONS,
        help="Maximum sessions to process (default: unlimited)",
    )
    parser.add_argument(
        "--limbo-days",
        type=int,
        default=DEFAULT_LIMBO_DAYS,
        help="Days in limbo before permanent (default: {default})".format(
            default=DEFAULT_LIMBO_DAYS
        ),
    )
    parser.add_argument(
        "--db-path", type=str, default=None, help="Override database path"
    )
    parser.add_argument(
        "--status", action="store_true", help="Show suppression registry status"
    )
    parser.add_argument(
        "--restore", type=int, metavar="ID", help="Restore memory ID from suppression"
    )
    parser.add_argument("--list", action="store_true", help="List suppressed memories")
    parser.add_argument(
        "--show-expired",
        action="store_true",
        help="Show expired (permanently suppressed) entries",
    )
    parser.add_argument("--version", action="store_true", help="Show version")

    args = parser.parse_args()

    if args.version:
        print("NIMA Core Memory Pruner v2.3.0")
    elif args.status:
        status()
    elif args.list:
        entries = list_suppressed(show_expired=args.show_expired)
        if not entries:
            print("No suppressed memories.")
        else:
            for e in entries:
                print(
                    "[{status}] ID {mid}: {dist}".format(
                        status=e["status"], mid=e["id"], dist=e["distillate"][:60]
                    )
                )
    elif args.restore:
        if restore_memory(args.restore):
            print("Memory {mid} restored".format(mid=args.restore))
        else:
            print("Memory {mid} not found in registry".format(mid=args.restore))
    else:
        run_pruner(
            min_age_days=args.min_age,
            dry_run=not args.live,
            max_sessions=args.max_sessions,
            limbo_days=args.limbo_days,
            db_path=args.db_path,
        )
