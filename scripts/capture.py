#!/usr/bin/env python3
"""
NIMA 2.0 — capture.py CLI
===========================
Capture memories directly from the command line, with full support for
Phase 6 extended memory types.

Usage:
    # Episodic (default)
    python capture.py "Fixed AtlasDB startup crash"

    # Case memory
    python capture.py --type case \
        --situation "AtlasDB crashes on startup" \
        --action "Delete corrupt records, regenerate Prisma" \
        --outcome "Server started successfully" \
        --confidence 0.95 \
        --domain databases

    # Synthesis memory
    python capture.py --type synthesis \
        --insight "Hebbian learning mirrors how Nova builds memory associations" \
        --domains AI neuroscience NIMA \
        --sparked-by David \
        --importance 0.85

    # Semantic memory
    python capture.py --type semantic "LadybugDB uses HNSW for vector search"

    # Profile fact (informs ProfileManager)
    python capture.py --type profile "David prefers direct, technical communication"

    # Skill memory
    python capture.py --type skill "Use doppler secrets get KEY --plain for all API keys"

Author: NIMA 2.0 Phase 6
Co-Authored-By: Nova <nova@nova.ai>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Bootstrap path
_repo_root = Path(__file__).parent.parent
if str(_repo_root) not in sys.path:
    sys.path.insert(0, str(_repo_root))


def cmd_episodic(args) -> int:
    """Store a generic memory via /memorize API."""
    import urllib.request
    import urllib.error

    payload = json.dumps(
        {
            "messages": [
                {"role": "user", "content": args.text, "who": args.user_id},
            ],
            "userId": args.user_id,
            "sessionKey": "capture-cli",
        }
    ).encode()

    try:
        req = urllib.request.Request(
            f"{args.base_url}/memorize",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read())
        print(f"✅ Stored: {result.get('message', 'ok')}")
        return 0
    except urllib.error.URLError as e:
        print(f"❌ NIMA API not reachable at {args.base_url}: {e}")
        print(
            "   Is the NIMA server running? Start with: python -m nima_core.api.server"
        )
        return 1


def cmd_case(args) -> int:
    """Store a case memory directly to CaseMemory."""
    from nima_core.cognition.case_memory import CaseMemory

    if not args.situation or not args.action or not args.outcome:
        print("❌ --situation, --action, and --outcome are required for case memories")
        return 1

    cm = CaseMemory()
    case_id = cm.store(
        situation=args.situation,
        action=args.action,
        outcome=args.outcome,
        confidence=args.confidence,
        domain=args.domain or "general",
    )
    print(f"✅ Case stored (id={case_id})")
    print(f"   Situation:  {args.situation}")
    print(f"   Action:     {args.action}")
    print(f"   Outcome:    {args.outcome}")
    print(f"   Confidence: {int(args.confidence * 100)}%")
    return 0


def cmd_synthesis(args) -> int:
    """Store a synthesis memory directly to SynthesisMemory."""
    from nima_core.cognition.synthesis_memory import SynthesisMemory

    if not args.insight:
        print("❌ --insight is required for synthesis memories")
        return 1

    sm = SynthesisMemory()
    synthesis_id = sm.store(
        insight=args.insight,
        domains=args.domains or [],
        sparked_by=args.sparked_by,
        importance=args.importance,
    )
    print(f"✅ Synthesis stored (id={synthesis_id})")
    print(f"   Insight:     {args.insight}")
    print(f"   Domains:     {', '.join(args.domains or [])}")
    if args.sparked_by:
        print(f"   Sparked by:  {args.sparked_by}")
    print(f"   Importance:  {int(args.importance * 100)}%")
    return 0


def cmd_generic_typed(args, memory_type: str) -> int:
    """Store semantic/profile/skill/procedural memories via /memorize with explicit type."""
    import urllib.request
    import urllib.error

    # For typed non-case/synthesis memories, send via memorize and let MemoryKernelExtractor
    # handle the type hint. We embed the type hint in the message content.
    content = args.text or ""
    payload = json.dumps(
        {
            "messages": [
                {
                    "role": "user",
                    "content": f"[{memory_type.upper()}] {content}",
                    "who": args.user_id,
                },
            ],
            "userId": args.user_id,
            "sessionKey": "capture-cli",
        }
    ).encode()

    try:
        req = urllib.request.Request(
            f"{args.base_url}/memorize",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read())
        print(
            f"✅ {memory_type.capitalize()} memory stored: {result.get('message', 'ok')}"
        )
        return 0
    except urllib.error.URLError as e:
        print(f"❌ NIMA API not reachable at {args.base_url}: {e}")
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="NIMA 2.0 memory capture CLI — store memories of any type",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    parser.add_argument(
        "text",
        nargs="?",
        default="",
        help="Memory text (for episodic/semantic/profile/skill/procedural)",
    )
    parser.add_argument(
        "--type",
        choices=[
            "episodic",
            "semantic",
            "procedural",
            "profile",
            "skill",
            "case",
            "synthesis",
        ],
        default="episodic",
        help="Memory type (default: episodic)",
    )
    parser.add_argument("--user-id", default="nova", help="User ID (default: nova)")
    parser.add_argument(
        "--base-url", default="http://localhost:8766", help="NIMA API base URL"
    )

    # Case memory args
    case_group = parser.add_argument_group("Case memory (--type case)")
    case_group.add_argument("--situation", help="Situation description")
    case_group.add_argument("--action", help="Action taken")
    case_group.add_argument("--outcome", help="Outcome of the action")
    case_group.add_argument(
        "--confidence", type=float, default=0.7, help="Confidence 0.0–1.0"
    )
    case_group.add_argument("--domain", default="general", help="Domain category")

    # Synthesis memory args
    synth_group = parser.add_argument_group("Synthesis memory (--type synthesis)")
    synth_group.add_argument("--insight", help="The synthesized insight")
    synth_group.add_argument(
        "--domains", nargs="+", help="Domains this insight crosses (space-separated)"
    )
    synth_group.add_argument("--sparked-by", help="Who or what sparked this insight")
    synth_group.add_argument(
        "--importance", type=float, default=0.7, help="Importance 0.0–1.0"
    )

    args = parser.parse_args()

    if args.type == "case":
        return cmd_case(args)
    elif args.type == "synthesis":
        return cmd_synthesis(args)
    elif args.type == "episodic":
        if not args.text:
            parser.error("Memory text required for episodic memories")
        return cmd_episodic(args)
    else:
        if not args.text:
            parser.error(f"Memory text required for {args.type} memories")
        return cmd_generic_typed(args, args.type)


if __name__ == "__main__":
    sys.exit(main())
