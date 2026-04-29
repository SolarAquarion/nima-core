"""CLI for the diagnostics package.

Usage:

    python3 -m nima_core.diagnostics                # human-readable, exit 0
    python3 -m nima_core.diagnostics --json         # machine-readable JSON
    python3 -m nima_core.diagnostics --strict       # exit 1 if any error
    python3 -m nima_core.diagnostics db.integrity   # run one check by name
    python3 -m nima_core.diagnostics --list         # list registered checks

Exit codes:

    0  — no errors (warnings are allowed unless --strict is combined with
         --treat-warn-as-error). ``--strict`` alone gates only on errors.
    1  — at least one check returned ``error`` and ``--strict`` was set.
    2  — invalid CLI arguments or an unknown check name.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import List, Optional

from . import registered_checks, run_all, run_check
from .types import DiagnosticsReport, Status

# ANSI escape codes for the human-readable renderer. We only emit them when
# stdout is a TTY so logs and CI captures stay clean.
_GREEN = "\033[32m"
_YELLOW = "\033[33m"
_RED = "\033[31m"
_DIM = "\033[2m"
_RESET = "\033[0m"


def _render_human(report: DiagnosticsReport, use_color: bool) -> str:
    """Format a report for terminal display, grouped by category."""
    lines: List[str] = []
    by_category: dict[str, List] = {}
    for c in report.checks:
        by_category.setdefault(c.category, []).append(c)

    icon = {
        Status.OK: ("✅", _GREEN),
        Status.WARN: ("⚠️ ", _YELLOW),
        Status.ERROR: ("❌", _RED),
        Status.SKIP: ("⏭️ ", _DIM),
    }

    for category in sorted(by_category):
        lines.append(f"━━ {category} ━━")
        for c in by_category[category]:
            sym, color = icon[c.status]
            head = f"  {sym} {c.name}: {c.summary}"
            if use_color:
                head = f"{color}{head}{_RESET}"
            lines.append(head)
            if c.status is not Status.OK and c.detail:
                for dline in c.detail.rstrip("\n").splitlines():
                    lines.append(f"      {dline}")
            if c.status is not Status.OK and c.fix_hint:
                hint = f"      ↳ {c.fix_hint}"
                if use_color:
                    hint = f"{_DIM}{hint}{_RESET}"
                lines.append(hint)
        lines.append("")

    summary = (
        f"{report.ok_count} ok · {report.warn_count} warn · "
        f"{report.error_count} error · {report.skip_count} skip "
        f"({report.duration_ms} ms)"
    )
    if use_color:
        if report.has_errors:
            summary = f"{_RED}{summary}{_RESET}"
        elif report.warn_count:
            summary = f"{_YELLOW}{summary}{_RESET}"
        else:
            summary = f"{_GREEN}{summary}{_RESET}"
    lines.append(summary)
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python3 -m nima_core.diagnostics",
        description="Run NIMA installation health checks.",
    )
    p.add_argument(
        "checks",
        nargs="*",
        help="Optional list of check names to run (default: all).",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON instead of the human-readable report.",
    )
    p.add_argument(
        "--strict",
        action="store_true",
        help="Exit non-zero if any check returns 'error' (suitable for CI).",
    )
    p.add_argument(
        "--treat-warn-as-error",
        action="store_true",
        help="With --strict, also fail on warnings.",
    )
    p.add_argument(
        "--list",
        action="store_true",
        help="List registered check names and exit.",
    )
    p.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color in human output (default: auto-detect TTY).",
    )
    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.list:
        for name in registered_checks():
            print(name)
        return 0

    only = args.checks or None
    if only:
        unknown = [n for n in only if n not in registered_checks()]
        if unknown:
            print(
                f"unknown check name(s): {', '.join(unknown)}",
                file=sys.stderr,
            )
            print(
                f"available: {', '.join(registered_checks())}",
                file=sys.stderr,
            )
            return 2

    report = run_all(only=only)

    if args.json:
        json.dump(report.to_dict(), sys.stdout, indent=2)
        sys.stdout.write("\n")
    else:
        use_color = (not args.no_color) and sys.stdout.isatty()
        print(_render_human(report, use_color=use_color))

    if args.strict:
        if report.has_errors:
            return 1
        if args.treat_warn_as_error and report.warn_count:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
