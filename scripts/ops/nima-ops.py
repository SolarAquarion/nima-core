#!/usr/bin/env python3
"""nima-ops — NIMA database operations CLI.

Centralises scattered database maintenance scripts into one discoverable
entry point. Each subcommand delegates to the underlying script with its
full argument set intact.

Usage:
    python scripts/ops/nima-ops.py <command> [options]
    python scripts/ops/nima-ops.py <command> --help

Available commands:
    backfill-embeddings      Re-embed stale/missing memory embeddings
    backfill-memory-type     Backfill memory_type and cortex via heuristics
    backfill-spatial         Backfill brain-spatial columns (lobe/region/cortex)
    backfill-workspace-path  Backfill workspace_path from session_key
    backfill-kernels         Backfill memory kernels for pending memory_nodes
    repair-db                Repair unified DB via VACUUM INTO + FTS5 rebuild
    repair-ner-log           Fix ner_extraction_log schema drift
    reprocess-affect         LLM-based affective reprocessing (Panksepp 7D)
    rebuild-graph            Full memory graph rebuild with NER extraction
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

# Add scripts/ to path so sibling modules and ops.* submodules are importable.
_SCRIPTS_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_SCRIPTS_DIR))


def _delegate(module_path: str, argv: list[str]) -> int:
    """Import module_path and call its main().

    module_path is a dotted import name relative to scripts/:
      'backfill_embeddings'       → scripts/backfill_embeddings.py
      'ops.repair_nima_db'        → scripts/ops/repair_nima_db.py

    Returns the exit code from main(), or 1 on import/runtime error.
    """
    try:
        mod = importlib.import_module(module_path)
        if not callable(getattr(mod, "main", None)):
            print(
                f"nima-ops: '{module_path}' has no callable main()",
                file=sys.stderr,
            )
            return 1
        _orig_argv = sys.argv
        try:
            sys.argv = [module_path.split(".")[-1]] + argv
            result = mod.main()
            return result if isinstance(result, int) else 0
        finally:
            sys.argv = _orig_argv
    except ImportError as exc:
        print(f"nima-ops: failed to load '{module_path}': {exc}", file=sys.stderr)
        return 1
    except SystemExit as exc:
        # sys.exit(0) or sys.exit(None) → success; int → use as-is;
        # sys.exit("error message") → treat as failure (exit 1).
        code = exc.code
        if code is None:
            return 0
        return code if isinstance(code, int) else 1


# (command, module_path, help_text)
_COMMANDS: dict[str, tuple[str, str]] = {
    "backfill-embeddings":     ("backfill_embeddings",        "Re-embed stale/missing memory embeddings to 768D"),
    "backfill-memory-type":    ("backfill_memory_type",        "Backfill memory_type and cortex via zero-LLM heuristics"),
    "backfill-spatial":        ("backfill_spatial",            "Backfill brain-spatial columns (lobe/region/cortex)"),
    "backfill-workspace-path": ("backfill_workspace_path",     "Backfill workspace_path from session_key"),
    "backfill-kernels":        ("ops.backfill_memory_kernels", "Backfill memory kernels for pending memory_nodes"),
    "repair-db":               ("ops.repair_nima_db",          "Repair unified DB via VACUUM INTO + FTS5 rebuild"),
    "repair-ner-log":          ("ops.repair_ner_log",          "Fix ner_extraction_log schema drift"),
    "reprocess-affect":        ("reprocess_affect_llm",        "LLM-based affective reprocessing (Panksepp 7D)"),
    "rebuild-graph":           ("rebuild_graph_with_ner",      "Full memory graph rebuild with NER extraction"),
}


def _print_help() -> None:
    print(__doc__.strip())
    print()
    print("Commands:")
    width = max(len(n) for n in _COMMANDS)
    for name, (_, help_text) in _COMMANDS.items():
        print(f"  {name:{width}}  {help_text}")


def main() -> int:
    argv = sys.argv[1:]

    if not argv or argv[0] in ("-h", "--help"):
        _print_help()
        return 0

    command = argv[0]
    remaining = argv[1:]

    if command not in _COMMANDS:
        print(f"nima-ops: unknown command '{command}'", file=sys.stderr)
        print("Run 'nima-ops --help' for available commands.", file=sys.stderr)
        return 1

    module_path, _ = _COMMANDS[command]
    return _delegate(module_path, remaining)


if __name__ == "__main__":
    sys.exit(main())
