#!/usr/bin/env python3
"""Wrapper script for memory_pruner.py"""
import sys
import os
from pathlib import Path

# Dynamically resolve the nima-core directory relative to this script's location
SCRIPT_DIR = Path(__file__).parent.resolve()
NIMA_CORE_PATH = str(SCRIPT_DIR)

# Set DB path via env var before importing
os.environ.setdefault("NIMA_DB_PATH", os.path.expanduser("~/.nima/memory/nima.db"))
os.environ.setdefault("NIMA_DATA_DIR", os.path.expanduser("~/.nima/memory"))

sys.path.insert(0, NIMA_CORE_PATH)

# Execute memory_pruner as __main__
if __name__ == "__main__":
    import runpy
    runpy.run_module("nima_core.memory_pruner", run_name="__main__")
