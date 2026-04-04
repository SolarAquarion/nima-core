"""AC-10: PrecogActions get_prep_context() is importable and callable."""

from __future__ import annotations

from pathlib import Path

import pytest


def test_get_prep_context_importable():
    """get_prep_context should be importable from nima_core.cognition.precog_actions."""
    from nima_core.cognition.precog_actions import get_prep_context

    assert callable(get_prep_context)


def test_get_prep_context_callable():
    """get_prep_context() should return None or a string (no crash)."""
    from nima_core.cognition.precog_actions import get_prep_context

    result = get_prep_context()
    assert result is None or isinstance(result, str), (
        f"Expected None or str, got {type(result)}"
    )


def test_query_enrichments_script_exists():
    """The query_enrichments.py script must exist in openclaw_hooks/nima-recall-live/."""
    script_path = (
        Path(__file__).resolve().parent.parent
        / "openclaw_hooks"
        / "nima-recall-live"
        / "query_enrichments.py"
    )
    assert script_path.exists(), f"query_enrichments.py not found at {script_path}"
