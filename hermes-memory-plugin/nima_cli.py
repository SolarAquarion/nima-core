#!/usr/bin/env python3
"""NIMA CLI — Command-line interface for the NIMA memory system.

Usage:
    python nima_cli.py status          # API health, memory count, federation
    python nima_cli.py recall <query>  # Test memory retrieval
    python nima_cli.py memorize <text> # Manually store a memory
    python nima_cli.py profile         # Show user profile
    python nima_cli.py affect          # Show current affect state
    python nima_cli.py sync            # Trigger federation sync
    python nima_cli.py test            # Run a full connectivity test

Environment (reads from ~/.nima/.env or shell):
    NIMA_API_URL      — NIMA server URL (default: http://127.0.0.1:8766)
    NIMA_BOT_NAME     — Memory namespace / userId for queries (default: $USER)
    NIMA_HUMAN_WHO    — Canonical human-author stamped on user-role rows
                        (default: "human"). Bot's name is never a valid
                        fallback — keeps the human's `who` distinct from
                        the namespace owner.
    NIMA_AGENT_ID     — Agent identity stamped on assistant-role rows
                        (default: hermes@hostname)
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional

__version__ = "2.1.0"

try:
    import requests
except ImportError:
    print("ERROR: requests is required. Install: pip install requests")
    sys.exit(1)


# Load .env from ~/.nima/.env if present
_ENV_PATH = Path.home() / ".nima" / ".env"
if _ENV_PATH.exists():
    with open(_ENV_PATH) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key not in os.environ:
                os.environ[key] = val


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


def _base_url() -> str:
    url = _env("NIMA_API_URL", "")
    if url:
        return url.rstrip("/")
    port = _env("NIMA_API_PORT", "8766")
    return f"http://127.0.0.1:{port}"


def _user_id() -> str:
    """Memory namespace owner — used as `userId` on /memorize and /retrieve."""
    return _env("NIMA_BOT_NAME", os.environ.get("USER", "user"))


def _human_who() -> str:
    """Canonical human-author identity — stamped on user-role rows.

    Mirrors the resolution shape used in __init__.py and the other hook
    integrations (PR #355). NIMA_BOT_NAME is NEVER a valid fallback for
    the human's `who` — that's what attributed every CLI-stored user
    turn to the bot before this fix.

    Strip + truthiness-check the env value: an explicitly-empty
    `NIMA_HUMAN_WHO=""` (or whitespace) must NOT win the fallback chain,
    or we'd write `who=""` and re-introduce the same drift class.
    """
    return _env("NIMA_HUMAN_WHO", "").strip() or "human"


def _agent_id() -> str:
    return _env("NIMA_AGENT_ID", f"hermes@{socket.gethostname()}")


class NimaCliError(Exception):
    """Raised when a NIMA CLI request fails."""
    pass


def _req(method: str, path: str, json_data: Optional[Dict] = None) -> Dict[str, Any]:
    url = f"{_base_url()}{path}"
    try:
        if method == "GET":
            resp = requests.get(url, timeout=15)
        elif method == "POST":
            resp = requests.post(url, json=json_data, timeout=30)
        else:
            raise ValueError(f"Unsupported method: {method}")
        resp.raise_for_status()
        return resp.json()
    except requests.exceptions.ConnectionError as exc:
        raise NimaCliError(f"Cannot connect to NIMA at {url}. Is the server running?") from exc
    except requests.exceptions.Timeout as exc:
        raise NimaCliError(f"Request to {url} timed out.") from exc
    except requests.exceptions.HTTPError as exc:
        raise NimaCliError(f"HTTP error: {exc}") from exc
    except Exception as exc:
        raise NimaCliError(f"Request failed: {exc}") from exc


def cmd_status(args: argparse.Namespace) -> None:
    """Show NIMA server status and memory overview."""
    print("═" * 60)
    print("  NIMA Memory System Status")
    print("═" * 60)

    # Health check
    t0 = time.time()
    health = _req("GET", "/health")
    latency = (time.time() - t0) * 1000

    status = health.get("status") or ("ok" if health.get("ok") else "unknown")
    version = health.get("version", "unknown")
    emoji = "✅" if status == "ok" else "❌"

    print(f"  API URL:      {_base_url()}")
    print(f"  Health:       {emoji} {status} (v{version})")
    print(f"  Latency:      {latency:.1f} ms")

    # Memory count
    try:
        result = _req("POST", "/retrieve", {
            "query": "*",
            "userId": _user_id(),
            "topK": 1,
            "types": [],
        })
        count = len(result.get("memories") or result.get("results") or [])
        print(f"  Memories:     {count} retrieved in last query")
    except Exception:
        print("  Memories:     unable to query count")

    # Federation
    try:
        fed = _req("GET", "/federation/peers")
        peers = fed.get("peers", [])
        print(f"  Federation:   {len(peers)} peer(s) known")
        for p in peers[:3]:
            print(f"                • {p}")
        if len(peers) > 3:
            print(f"                ... and {len(peers) - 3} more")
    except NimaCliError:
        print("  Federation:   endpoint not available (server may be standalone)")
    except Exception:
        print("  Federation:   endpoint not available")

    print("═" * 60)
    print(f"  Config:  user={_user_id()}  agent={_agent_id()}")
    print("═" * 60)


def cmd_recall(args: argparse.Namespace) -> None:
    """Query NIMA memory mesh."""
    query = " ".join(args.query)
    if not query:
        print("Usage: nima recall <query>")
        raise SystemExit(1)

    print(f"Query: {query!r}")
    print("—" * 50)

    result = _req("POST", "/retrieve", {
        "query": query,
        "userId": _user_id(),
        "topK": args.top_k,
        "types": args.types.split(",") if args.types else [],
        "method": "hebbian_rrf",
    })

    memories = result.get("memories") or result.get("results") or []
    if not memories:
        print("No memories found.")
        return

    for i, m in enumerate(memories, 1):
        text = (m.get("content") or m.get("text") or "").strip()
        mtype = m.get("memory_type") or m.get("type") or "memory"
        score = m.get("score") or m.get("relevance")
        score_str = f" [{score:.3f}]" if isinstance(score, (int, float)) else ""
        print(f"{i}. [{mtype}]{score_str}")
        print(f"   {text[:300]}{'...' if len(text) > 300 else ''}")
        print()


def cmd_memorize(args: argparse.Namespace) -> None:
    """Manually store a memory."""
    text = " ".join(args.text)
    if not text:
        print("Usage: nima memorize <text>")
        raise SystemExit(1)

    ts = int(time.time())
    result = _req("POST", "/memorize", {
        "messages": [
            {"role": "user", "content": text, "who": _human_who()},
        ],
        "userId": _user_id(),
        "sessionKey": f"cli-{ts}",
        "conversationId": f"cli-{ts}",
        "boundaryDetection": False,
        "sessionEnded": False,
    })

    print("✓ Memory stored.")
    print(json.dumps(result, indent=2))


def cmd_profile(args: argparse.Namespace) -> None:
    """Fetch user profile from NIMA."""
    profile = _req("GET", f"/profile/{urllib.parse.quote(_user_id(), safe='')}")
    print(json.dumps(profile, indent=2))


def cmd_affect(args: argparse.Namespace) -> None:
    """Infer affect from text or show current state."""
    text = " ".join(args.text) if args.text else ""

    # Try to import the analyzer
    try:
        from affect_analyzer import infer_affect, format_affect, dominant_affect
    except ImportError:
        try:
            from .affect_analyzer import infer_affect, format_affect, dominant_affect
        except ImportError:
            print("ERROR: Cannot import affect_analyzer.")
            raise SystemExit(1)

    if text:
        vector = infer_affect(text)
        print(f"Text: {text!r}")
        print(f"Affect: {format_affect(vector)}")
        dom, val = dominant_affect(vector)
        print(f"Dominant: {dom}={val:.2f}")
    else:
        print("Provide text to analyze: nima affect <text>")
        print("\nPanksepp 7-affect system:")
        print("  SEEKING — curiosity, exploration, anticipation")
        print("  RAGE     — anger, frustration, injustice")
        print("  FEAR     — threat, anxiety, worry")
        print("  LUST     — desire, passion, craving")
        print("  CARE     — nurturing, love, empathy")
        print("  PANIC    — distress, grief, loneliness")
        print("  PLAY     — joy, humor, social bonding")


def cmd_sync(args: argparse.Namespace) -> None:
    """Trigger federation sync check."""
    print("Checking federation sync...")
    result = _req("GET", "/federation/peers")
    peers = result.get("peers", [])
    print(f"Peers: {len(peers)}")
    for p in peers:
        print(f"  • {p}")
    print("\nSync check complete. (Full sync is server-side periodic.)")


def cmd_test(args: argparse.Namespace) -> None:
    """Run a full connectivity and functionality test."""
    print("═" * 60)
    print("  NIMA Connectivity Test")
    print("═" * 60)

    # 1. Health
    print("\n1. Health check...")
    try:
        health = _req("GET", "/health")
        print(f"   ✅ {health}")
    except Exception as exc:
        print(f"   ❌ {exc}")
        return

    # 2. Store
    print("\n2. Store test memory...")
    try:
        ts = int(time.time())
        store = _req("POST", "/memorize", {
            "messages": [
                {"role": "user", "content": "NIMA CLI test memory", "who": _human_who()},
            ],
            "userId": _user_id(),
            "sessionKey": f"cli-test-{ts}",
            "conversationId": f"cli-test-{ts}",
            "boundaryDetection": False,
            "sessionEnded": False,
        })
        print(f"   ✓ Stored: {store.get('memory_id') or store.get('id') or 'ok'}")
    except Exception as exc:
        print(f"   ✗ {exc}")

    # 3. Retrieve
    print("\n3. Retrieve test...")
    try:
        result = _req("POST", "/retrieve", {
            "query": "test memory",
            "userId": _user_id(),
            "topK": 5,
            "types": [],
        })
        memories = result.get("memories") or result.get("results") or []
        print(f"   ✓ Found {len(memories)} memory/ies")
    except Exception as exc:
        print(f"   ✗ {exc}")

    # 4. Profile
    print("\n4. Profile fetch...")
    try:
        profile = _req("GET", f"/profile/{urllib.parse.quote(_user_id(), safe='')}")
        facts = len(profile.get("facts", []))
        print(f"   ✓ Profile has {facts} fact(s)")
    except Exception as exc:
        print(f"   ✗ {exc}")

    # 5. Federation
    print("\n5. Federation check...")
    try:
        fed = _req("GET", "/federation/peers")
        peers = fed.get("peers", [])
        print(f"   ✓ {len(peers)} peer(s)")
    except NimaCliError:
        print("   ℹ Federation endpoint not available (standalone mode)")
    except Exception as exc:
        print(f"   ℹ {exc}")

    print("\n" + "═" * 60)
    print("  Test complete!")
    print("═" * 60)

    # Don't exit with error on federation 404
    sys.exit(0)


def _positive_int(val: str) -> int:
    iv = int(val)
    if iv <= 0:
        raise argparse.ArgumentTypeError(f"must be positive, got {val}")
    return iv


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="nima",
        description="NIMA Memory System CLI",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # status
    p_status = sub.add_parser("status", help="Show NIMA server status")
    p_status.set_defaults(func=cmd_status)

    # recall
    p_recall = sub.add_parser("recall", help="Query memories")
    p_recall.add_argument("query", nargs="+", help="Search query")
    p_recall.add_argument("--top-k", type=_positive_int, default=5, help="Max results")
    p_recall.add_argument("--types", default="", help="Comma-separated memory types")
    p_recall.set_defaults(func=cmd_recall)

    # memorize
    p_mem = sub.add_parser("memorize", help="Store a memory")
    p_mem.add_argument("text", nargs="+", help="Memory text")
    p_mem.set_defaults(func=cmd_memorize)

    # profile
    p_prof = sub.add_parser("profile", help="Fetch user profile")
    p_prof.set_defaults(func=cmd_profile)

    # affect
    p_aff = sub.add_parser("affect", help="Analyze emotional affect")
    p_aff.add_argument("text", nargs="*", help="Text to analyze (optional)")
    p_aff.set_defaults(func=cmd_affect)

    # sync
    p_sync = sub.add_parser("sync", help="Check federation sync")
    p_sync.set_defaults(func=cmd_sync)

    # test
    p_test = sub.add_parser("test", help="Run connectivity test")
    p_test.set_defaults(func=cmd_test)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
