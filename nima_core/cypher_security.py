#!/usr/bin/env python3
"""Cypher Security Module — Safe string escaping for Cypher queries.

LadybugDB (Kùzu) does NOT support parameterized Cypher queries,
so string escaping is the only defense against injection attacks.

This module provides escaping and validation functions for ALL
user-controlled data before embedding in Cypher queries.

Usage:
    from nima_core.cypher_security import escape_cypher, validate_layer_names

    # Escape user input
    safe_string = escape_cypher(user_input)

    # Validate layer names
    safe_layers = validate_layer_names(["episodic", "semantic"])
"""

from __future__ import annotations

import re
from typing import Any, List


def escape_cypher(s: Any) -> str:
    """Escape strings for safe use in Cypher queries.

    LadybugDB (Kùzu) does NOT support parameterized Cypher queries,
    so string escaping is the only defense against injection.

    Backslashes MUST be escaped before single quotes to avoid
    double-escaping (e.g. \\' becoming \\\\' instead of \\').

    Must be applied to ALL user-controlled or external data before
    embedding in Cypher query strings.

    Args:
        s: String to escape

    Returns:
        Escaped string safe for Cypher string literals
    """
    if not isinstance(s, str):
        s = str(s)

    # Remove null bytes (can terminate strings in some contexts)
    s = s.replace("\x00", "")

    # Escape backslashes first (order matters!)
    s = s.replace("\\", "\\\\")

    # Escape single quotes
    s = s.replace("'", "\\'")

    # Escape newlines and tabs to prevent query breaking
    s = s.replace("\n", "\\n")
    s = s.replace("\r", "\\r")
    s = s.replace("\t", "\\t")

    # Escape Cypher comment markers to prevent comment injection
    s = s.replace("//", "\\/\\/")
    s = s.replace("/*", "\\/\\*")
    s = s.replace("*/", "\\*\\/")

    return s


# Backwards compatibility alias
_escape = escape_cypher


def validate_layer_names(layers: List[str]) -> List[str]:
    """Validate and escape memory layer names for safe Cypher query construction.

    Memory layer names are user-controlled and must be validated before
    embedding in Cypher queries. This function implements defense-in-depth:
    whitelist validation + regex validation + escaping.

    Args:
        layers: List of memory layer names to validate and escape

    Returns:
        List of validated and escaped layer names safe for Cypher

    Raises:
        ValueError: If any layer name is invalid or potentially malicious
    """
    # Whitelist of known valid memory layer types
    VALID_LAYERS = {
        "contemplation",
        "episodic",
        "semantic",
        "legacy_vsa",
        "procedural",
        "working",
        "sensory",
    }

    validated_layers = []
    for layer in layers:
        if not isinstance(layer, str):
            raise ValueError(f"Layer name must be string, got {type(layer).__name__}")

        # Remove null bytes and whitespace
        layer = layer.replace("\x00", "").strip()

        if not layer:
            raise ValueError("Layer name cannot be empty")

        # Whitelist check (preferred)
        if layer in VALID_LAYERS:
            validated_layers.append(layer)
            continue

        # Fallback: validate against alphanumeric + underscore pattern
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9_]{0,31}$", layer):
            raise ValueError(
                f"Invalid layer name '{layer}': must start with letter, "
                f"contain only alphanumeric/underscore, max 32 chars"
            )

        # Apply escaping as defense-in-depth (even though validated)
        validated_layers.append(escape_cypher(layer))

    return validated_layers


# Backwards compatibility alias
_validate_and_escape_layers = validate_layer_names


def sanitize_numeric(value: int, min_val: int = 0, max_val: int = 10000) -> int:
    """Sanitize numeric parameters for Cypher queries.

    Prevents injection attacks via numeric parameters (e.g., LIMIT clauses).

    Args:
        value: Numeric value to sanitize
        min_val: Minimum allowed value
        max_val: Maximum allowed value

    Returns:
        Sanitized integer value

    Raises:
        ValueError: If value is not a valid integer or outside allowed range
    """
    try:
        num = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"Value must be numeric, got {type(value).__name__}")

    if num < min_val or num > max_val:
        raise ValueError(f"Value {num} out of range [{min_val}, {max_val}]")

    return num


__all__ = [
    "escape_cypher",
    "_escape",  # Backwards compatibility
    "validate_layer_names",
    "_validate_and_escape_layers",  # Backwards compatibility
    "sanitize_numeric",
]
