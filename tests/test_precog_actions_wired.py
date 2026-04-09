"""AC-10: PrecogActions get_prep_context() is importable and callable."""

from __future__ import annotations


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


