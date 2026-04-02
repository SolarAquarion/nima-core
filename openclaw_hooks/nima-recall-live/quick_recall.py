#!/usr/bin/env python3
"""
DEPRECATED HELPER
-----------------
quick_recall.py depended on older standalone recall wiring that is no longer
part of the active unified-SQLite recall path.

Use the active OpenClaw recall hook/runtime instead of this helper.
"""

import sys


def main() -> None:
    print(
        "quick_recall.py is deprecated and no longer supported in the active "
        "unified-SQLite NIMA runtime.",
        file=sys.stderr,
    )
    sys.exit(1)


if __name__ == "__main__":
    main()
