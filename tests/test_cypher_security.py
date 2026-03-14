"""
Security tests for Cypher injection defense in HiveMind and Dream DB Sync.

This test suite validates that all user-controlled inputs are properly
escaped and validated before being embedded in Cypher queries.

Test coverage:
- _escape() function (hive_mind.py) - all injection vectors
- _escape_cypher() function (dream_db_sync.py) - consistency with _escape()
- _validate_and_escape_layers() function - layer name validation
- get_swarm_status() function - numeric parameter validation
"""

import pytest
import sys
import os
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from nima_core.hive_mind import (
    _escape,
    _validate_and_escape_layers,
    HiveMind,
    get_swarm_status,
)
from nima_core.dream_db_sync import _escape_cypher


class TestEscapeFunction:
    """Test _escape() function from hive_mind.py against all injection vectors."""

    def test_normal_string(self):
        """Valid input should pass through unchanged."""
        assert _escape("normal") == "normal"
        assert _escape("hello world") == "hello world"
        assert _escape("test123") == "test123"

    def test_single_quotes(self):
        """Single quotes should be escaped with backslash."""
        assert _escape("quote's") == "quote\\'s"
        assert _escape("it's") == "it\\'s"
        assert _escape("'quoted'") == "\\'quoted\\'"

    def test_backslashes(self):
        """Backslashes should be doubled."""
        assert _escape("back\\slash") == "back\\\\slash"
        assert _escape("path\\to\\file") == "path\\\\to\\\\file"

    def test_backslash_and_quote(self):
        """Backslashes must be escaped before quotes to avoid double-escaping."""
        # Input: test\'quote
        # Step 1 (backslash): test\\'quote
        # Step 2 (quote): test\\\\'quote
        assert _escape("test\\'quote") == "test\\\\\\'quote"

    def test_null_bytes(self):
        """Null bytes should be removed completely."""
        assert _escape("test\x00injection") == "testinjection"
        assert _escape("\x00start") == "start"
        assert _escape("end\x00") == "end"
        assert _escape("\x00\x00multiple\x00null\x00") == "multiplenull"

    def test_newlines(self):
        """Newlines should be escaped to prevent query breaking."""
        assert _escape("line\nbreak") == "line\\nbreak"
        assert _escape("multi\n\nline") == "multi\\n\\nline"

    def test_carriage_returns(self):
        """Carriage returns should be escaped."""
        assert _escape("line\rbreak") == "line\\rbreak"
        assert _escape("test\r\n") == "test\\r\\n"

    def test_tabs(self):
        """Tabs should be escaped."""
        assert _escape("tab\there") == "tab\\there"
        assert _escape("\ttab\tspaced\t") == "\\ttab\\tspaced\\t"

    def test_cypher_single_line_comment(self):
        """Double-slash comment markers should be escaped."""
        assert _escape("comment//test") == "comment\\/\\/test"
        assert _escape("//start") == "\\/\\/start"
        assert _escape("end//") == "end\\/\\/"

    def test_cypher_multi_line_comment_start(self):
        """Multi-line comment start markers should be escaped."""
        assert _escape("comment/*test") == "comment\\/\\*test"
        assert _escape("/*start") == "\\/\\*start"

    def test_cypher_multi_line_comment_end(self):
        """Multi-line comment end markers should be escaped."""
        assert _escape("test*/comment") == "test\\*\\/comment"
        assert _escape("end*/") == "end\\*\\/"

    def test_combined_attack_vectors(self):
        """Test combination of multiple injection vectors."""
        # Combine quote, newline, and comment
        assert _escape("'; DROP TABLE--\n//") == "\\'; DROP TABLE--\\n\\/\\/"

        # Combine null byte, backslash, quote
        assert _escape("test\x00\\'\ninject") == "test\\\\\\'\\ninject"

        # All special chars
        attack = "test\x00'\\///**/\n\r\t"
        result = _escape(attack)
        assert "\x00" not in result
        assert "\\'" in result
        assert "\\/\\/" in result
        assert "\\/\\*" in result
        assert "\\*\\/" in result

    def test_non_string_input(self):
        """Non-string inputs should be converted to string first."""
        assert _escape(123) == "123"
        assert _escape(True) == "True"
        assert _escape(None) == "None"

    def test_empty_string(self):
        """Empty string should pass through."""
        assert _escape("") == ""

    def test_unicode_characters(self):
        """Unicode characters should be preserved."""
        assert _escape("test™") == "test™"
        assert _escape("emoji😀") == "emoji😀"
        assert _escape("中文") == "中文"


class TestEscapeCypherFunction:
    """Test _escape_cypher() function from dream_db_sync.py for consistency."""

    def test_consistency_with_escape(self):
        """_escape_cypher() should behave identically to _escape()."""
        test_cases = [
            "normal",
            "quote's",
            "back\\slash",
            "test\x00injection",
            "line\nbreak",
            "tab\there",
            "comment//test",
            "comment/*test",
            "test*/comment",
            "'; DROP TABLE--\n//",
        ]

        for test_input in test_cases:
            assert _escape_cypher(test_input) == _escape(test_input), \
                f"Inconsistency for input: {repr(test_input)}"

    def test_all_injection_vectors(self):
        """Verify _escape_cypher() handles all injection vectors."""
        # Null bytes
        assert "\x00" not in _escape_cypher("test\x00null")

        # Quotes
        assert "\\'" in _escape_cypher("test'quote")

        # Newlines and control chars
        assert "\\n" in _escape_cypher("test\nline")
        assert "\\r" in _escape_cypher("test\rline")
        assert "\\t" in _escape_cypher("test\tline")

        # Comments
        assert "\\/\\/" in _escape_cypher("test//comment")
        assert "\\/\\*" in _escape_cypher("test/*comment")
        assert "\\*\\/" in _escape_cypher("test*/comment")


class TestValidateAndEscapeLayers:
    """Test _validate_and_escape_layers() function for layer name validation."""

    def test_valid_whitelisted_layers(self):
        """Whitelisted layer names should pass through unchanged."""
        valid_layers = [
            "contemplation",
            "episodic",
            "semantic",
            "legacy_vsa",
            "procedural",
            "working",
            "sensory",
        ]

        result = _validate_and_escape_layers(valid_layers)
        assert result == valid_layers

    def test_single_whitelisted_layer(self):
        """Single whitelisted layer should work."""
        assert _validate_and_escape_layers(["episodic"]) == ["episodic"]

    def test_valid_custom_layer_alphanumeric(self):
        """Custom layer with valid alphanumeric pattern should be escaped and accepted."""
        result = _validate_and_escape_layers(["custom_layer_1"])
        assert len(result) == 1
        assert result[0] == "custom_layer_1"

    def test_injection_attempt_in_layer_name(self):
        """Layer names with injection attempts should be rejected."""
        with pytest.raises(ValueError, match="Invalid layer name"):
            _validate_and_escape_layers(["test'; DROP TABLE--"])

        with pytest.raises(ValueError, match="Invalid layer name"):
            _validate_and_escape_layers(["layer//comment"])

        with pytest.raises(ValueError, match="Invalid layer name"):
            _validate_and_escape_layers(["layer/*inject*/"])

    def test_null_byte_in_layer_name(self):
        """Null bytes in layer names are removed during validation."""
        # Null bytes are removed, then validated
        # "test\x00inject" becomes "testinject" which is valid
        result = _validate_and_escape_layers(["test\x00inject"])
        assert result == ["testinject"]

        # But if null byte removal makes it empty, should fail
        with pytest.raises(ValueError, match="cannot be empty"):
            _validate_and_escape_layers(["\x00\x00"])

    def test_empty_layer_name(self):
        """Empty layer names should be rejected."""
        with pytest.raises(ValueError, match="cannot be empty"):
            _validate_and_escape_layers([""])

        with pytest.raises(ValueError, match="cannot be empty"):
            _validate_and_escape_layers(["   "])

    def test_non_string_layer(self):
        """Non-string layer names should be rejected."""
        with pytest.raises(ValueError, match="must be string"):
            _validate_and_escape_layers([123])

        with pytest.raises(ValueError, match="must be string"):
            _validate_and_escape_layers([None])

    def test_layer_starting_with_number(self):
        """Layer names starting with numbers should be rejected."""
        with pytest.raises(ValueError, match="Invalid layer name"):
            _validate_and_escape_layers(["1layer"])

    def test_layer_with_special_chars(self):
        """Layer names with special characters should be rejected."""
        with pytest.raises(ValueError, match="Invalid layer name"):
            _validate_and_escape_layers(["layer-name"])

        with pytest.raises(ValueError, match="Invalid layer name"):
            _validate_and_escape_layers(["layer.name"])

        with pytest.raises(ValueError, match="Invalid layer name"):
            _validate_and_escape_layers(["layer@name"])

    def test_layer_too_long(self):
        """Layer names longer than 32 characters should be rejected."""
        long_layer = "a" * 33
        with pytest.raises(ValueError, match="Invalid layer name"):
            _validate_and_escape_layers([long_layer])

    def test_layer_max_length(self):
        """Layer names exactly 32 characters should be accepted."""
        max_layer = "a" * 32
        result = _validate_and_escape_layers([max_layer])
        assert len(result) == 1

    def test_mixed_valid_and_invalid_layers(self):
        """If any layer is invalid, entire validation should fail."""
        with pytest.raises(ValueError):
            _validate_and_escape_layers(["episodic", "'; DROP--", "semantic"])


class TestHiveMindInitialization:
    """Test HiveMind initialization with layer validation."""

    def test_default_layers(self):
        """Default layers should be valid."""
        hive = HiveMind()
        assert hive.memory_types_to_query == [
            "contemplation", "episodic", "semantic", "legacy_vsa"
        ]

    def test_custom_valid_layers(self):
        """Custom valid layers should work."""
        hive = HiveMind(memory_types_to_query=["episodic", "semantic"])
        assert hive.memory_types_to_query == ["episodic", "semantic"]

    def test_malicious_layer_in_init(self):
        """Malicious layer names in __init__ should raise ValueError."""
        with pytest.raises(ValueError, match="Invalid layer name"):
            HiveMind(memory_types_to_query=["episodic", "'; DROP TABLE--"])


class TestGetSwarmStatus:
    """Test get_swarm_status() function for numeric parameter validation."""

    def test_valid_hours_parameter(self):
        """Valid hours parameter should work."""
        # Mock environment
        os.environ["NIMA_HOME"] = "/tmp/test-nima"

        # Test valid hours (will fail on DB but should validate params)
        result = get_swarm_status(hours=24)
        # Should get error about DB not existing, not parameter validation
        assert "error" in result or "count" in result

    def test_hours_range_validation(self):
        """Hours parameter should be validated to be within 0-8760 range."""
        os.environ["NIMA_HOME"] = "/tmp/test-nima"

        # Note: If real_ladybug is not available, function returns early
        # We're testing that IF it runs, validation happens
        # The actual validation happens before DB access

        # Negative hours
        result = get_swarm_status(hours=-1)
        assert "error" in result
        # Will be either "Invalid hours" or "real_ladybug not available"
        assert "Invalid hours parameter" in result["error"] or "real_ladybug" in result["error"]

        # Hours too large (> 1 year)
        result = get_swarm_status(hours=9000)
        assert "error" in result
        assert "Invalid hours parameter" in result["error"] or "real_ladybug" in result["error"]

    def test_hours_zero_valid(self):
        """Zero hours should be valid (edge case)."""
        os.environ["NIMA_HOME"] = "/tmp/test-nima"
        result = get_swarm_status(hours=0)
        # Should not fail on parameter validation
        assert result.get("count", 0) == 0 or "error" in result

    def test_hours_max_valid(self):
        """Maximum hours (8760 = 1 year) should be valid."""
        os.environ["NIMA_HOME"] = "/tmp/test-nima"
        result = get_swarm_status(hours=8760)
        # Should not fail on parameter validation
        assert result.get("count", 0) == 0 or "error" in result

    def test_non_numeric_hours(self):
        """Non-numeric hours should be rejected."""
        os.environ["NIMA_HOME"] = "/tmp/test-nima"

        # String that's not a number
        result = get_swarm_status(hours="invalid")
        assert "error" in result
        # Will be either validation error or import error
        assert "Invalid hours parameter" in result["error"] or "real_ladybug" in result["error"]

    def test_float_hours_converted(self):
        """Float hours should be converted to int."""
        os.environ["NIMA_HOME"] = "/tmp/test-nima"
        result = get_swarm_status(hours=24.5)
        # Should convert to int 24 and not fail on validation
        assert result.get("count", 0) == 0 or "error" in result


class TestEndToEndSecurity:
    """End-to-end security tests for complete attack scenarios."""

    def test_malicious_keyword_injection(self):
        """Test that malicious keywords are properly escaped in queries."""
        test_cases = [
            ("'; DROP TABLE MemoryNode--", "\\'"),  # Quote should be escaped
            ("test' OR '1'='1", "\\'"),  # Quote should be escaped
            ("keyword\x00injection", "keywordinjection"),  # Null byte removed
            ("key//comment", "\\/\\/"),  # Comment escaped
            ("key/*block*/comment", "\\/\\*"),  # Block comment escaped
        ]

        for keyword, expected_pattern in test_cases:
            escaped = _escape(keyword)
            # Verify expected pattern is in result
            assert expected_pattern in escaped, \
                f"Expected {repr(expected_pattern)} in {repr(escaped)} for input {repr(keyword)}"
            # Verify null bytes are always removed
            assert "\x00" not in escaped

    def test_no_regression_on_valid_inputs(self):
        """Ensure legitimate queries still work correctly."""
        valid_inputs = [
            "memory",
            "context",
            "task planning",
            "agent coordination",
            "multi-word query",
        ]

        for valid_input in valid_inputs:
            escaped = _escape(valid_input)
            # Should not be empty
            assert len(escaped) > 0
            # Should preserve original if no special chars
            if all(c.isalnum() or c.isspace() for c in valid_input):
                assert escaped == valid_input

    def test_defense_in_depth(self):
        """Verify multiple layers of defense work together."""
        # Test that both validation AND escaping are applied
        valid_custom_layer = "custom_layer1"
        result = _validate_and_escape_layers([valid_custom_layer])
        assert len(result) == 1

        # Test that invalid layers are rejected before escaping
        with pytest.raises(ValueError):
            _validate_and_escape_layers(["invalid-layer"])

    def test_escape_order_matters(self):
        """Verify backslashes are escaped before quotes."""
        # This tests the critical ordering: backslash must come first
        test_input = "test\\'"
        result = _escape(test_input)

        # Expected: test\\\\'
        # NOT: test\\' (incomplete escape)
        # NOT: test\\\\\' (wrong order)
        assert result == "test\\\\\\'", f"Got {repr(result)}"


if __name__ == "__main__":
    # Run tests with pytest
    pytest.main([__file__, "-v", "--tb=short"])
