"""
DEPRECATED: migrate_sqlite_to_ladybug.py

This script is deprecated in NIMA 2.0. LadybugDB has been replaced by the
unified SQLite database with sqlite-vec and GraphQLite extensions.

Use scripts/migrate_to_unified_db.py instead.

This file is kept for backward compatibility only and will be removed in v4.0.
"""

from __future__ import annotations

import sys


def main():
    print("=" * 70)
    print("DEPRECATED: migrate_sqlite_to_ladybug.py")
    print("=" * 70)
    print()
    print("LadybugDB has been deprecated in NIMA 2.0.")
    print()
    print("The unified SQLite database (nima.db) with sqlite-vec and GraphQLite")
    print("extensions now provides all functionality:")
    print("  - sqlite-vec: Native vector search (replaces LadybugDB HNSW)")
    print("  - GraphQLite: Cypher queries + PageRank/Louvain (replaces KuzuDB)")
    print()
    print("TO MIGRATE:")
    print("  python3 scripts/migrate_to_unified_db.py")
    print()
    print("For more information, see docs/NIMA_2_SPEC.md")
    print("=" * 70)
    sys.exit(1)


if __name__ == "__main__":
    main()
