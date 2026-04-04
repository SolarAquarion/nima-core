#!/usr/bin/env python3
"""
NIMA Recall Enrichments — Precognitive Prep + Response Modulation.

Standalone script called by nima-recall-live hook to inject:
  - Precognitive preparation context (AC-10)
  - Response modulation guidance from affect state (AC-11)

Output: JSON with "prep" and "mod" keys (empty string when unavailable).

Usage:
    python3 query_enrichments.py
"""

import json
import os
import sys

# Ensure nima-core is importable
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_THIS_DIR, "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)


def get_prep() -> str:
    """Retrieve cached precognitive preparation context."""
    try:
        from nima_core.cognition.precog_actions import get_prep_context

        result = get_prep_context()
        return result if result else ""
    except Exception:
        return ""


def get_modulation() -> str:
    """Generate response-style guidance from current affect state."""
    try:
        from nima_core.cognition.dynamic_affect import get_affect_system
        from nima_core.cognition.response_modulator_v2 import GenericResponseModulator

        affect = get_affect_system()
        modulator = GenericResponseModulator(affect)
        guidance = modulator.format_for_prompt()
        return guidance if guidance else ""
    except Exception:
        return ""


if __name__ == "__main__":
    result = {"prep": get_prep(), "mod": get_modulation()}
    print(json.dumps(result))
