"""AC-11: ResponseModulator can produce guidance."""

from __future__ import annotations

import pytest


def test_generic_response_modulator_format_for_prompt():
    """GenericResponseModulator.format_for_prompt() should return a non-empty string."""
    from nima_core.cognition.response_modulator_v2 import GenericResponseModulator
    from nima_core.cognition.dynamic_affect import DynamicAffectSystem

    system = DynamicAffectSystem(identity_name="test_agent")
    modulator = GenericResponseModulator(system)

    result = modulator.format_for_prompt()
    assert isinstance(result, str), f"Expected str, got {type(result)}"
    assert len(result) > 0, "format_for_prompt() returned empty string"


def test_get_affect_system_returns_instance():
    """get_affect_system() should return a DynamicAffectSystem instance."""
    from nima_core.cognition.dynamic_affect import get_affect_system, DynamicAffectSystem

    system = get_affect_system(identity_name="test_agent_2")
    assert isinstance(system, DynamicAffectSystem)
