#!/usr/bin/env python3
"""
Mint a single-use federation admission token for a new leaf node.

Run on the hub machine. Writes a row to the hub DB's ``admission_tokens``
table (see ``nima_core/federation/jwt.py``). The resulting token is then
handed out-of-band to the leaf operator, who feeds it to
``scripts/federation_provision_leaf.py``.

Usage:
    python3 scripts/federation_mint_admission_token.py \
        --node-id leaf-alice \
        [--ttl 3600] \
        [--db /path/to/hub.db]

The token is printed to stdout. Copy it to the leaf operator via a
secure channel (e.g., Signal, 1Password shared item). The token is
single-use and expires after ``--ttl`` seconds (default 1 hour).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from nima_core.federation.jwt import generate_admission_token


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--node-id",
        required=True,
        help="Stable identifier for the leaf being admitted (e.g., leaf-alice).",
    )
    parser.add_argument(
        "--ttl",
        type=int,
        default=3600,
        help="Token TTL in seconds (default 3600 = 1 hour).",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Hub DB path. Defaults to NIMA_DB_PATH from config (~/.nima/memory/nima.db).",
    )
    return parser.parse_args()


def main() -> int:
    args = _parse_args()
    db_path = Path(args.db).expanduser() if args.db else None
    token = generate_admission_token(
        args.node_id, db_path=db_path, ttl_seconds=args.ttl
    )
    print(token)
    print(
        f"\n  node_id: {args.node_id}\n  ttl:     {args.ttl}s\n"
        "  Share this token with the leaf operator over a secure channel.\n"
        "  It is single-use and will be invalidated on first successful admit.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
