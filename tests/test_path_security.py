#!/usr/bin/env python3
"""
Security Tests for Path Injection Prevention

Tests the path sanitization utilities against various path traversal attacks.
Run with: pytest tests/test_path_security.py -v

CVSS 5.5 - Path Injection Vulnerability
"""

import os
import sys
import tempfile
from pathlib import Path

# Add nima_core to path
sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from nima_core.security import sanitize_path_component, validate_path_within_base, SecurityError
from nima_core.security.path_utils import MALICIOUS_PATH_INPUTS


class TestSanitizePathComponent:
    """Tests for sanitize_path_component()"""
    
    def test_normal_inputs(self):
        """Normal inputs should pass through with minimal changes."""
        assert sanitize_path_component("agent") == "agent"
        assert sanitize_path_component("my_agent") == "my_agent"
        assert sanitize_path_component("agent-123") == "agent-123"
        assert sanitize_path_component("MyAgent2") == "MyAgent2"
    
    def test_path_traversal_basic(self):
        """Basic path traversal attempts should be neutralized."""
        result = sanitize_path_component("../../etc/passwd")
        assert ".." not in result
        assert "/" not in result
        # Slashes become underscores: etc_passwd (still secure)
        assert result == "etc_passwd"
    
    def test_path_traversal_complex(self):
        """Complex path traversal attempts should be neutralized."""
        result = sanitize_path_component("test/../../../root/.ssh/id_rsa")
        assert ".." not in result
        assert "/" not in result
        # Slashes become underscores (still secure)
        assert result == "test_root_ssh_id_rsa"
    
    def test_windows_path_traversal(self):
        """Windows-style path traversal should be neutralized."""
        result = sanitize_path_component("..\\..\\windows\\system32")
        assert ".." not in result
        assert "\\" not in result
    
    def test_absolute_paths(self):
        """Absolute paths should be sanitized."""
        result = sanitize_path_component("/etc/passwd")
        assert "/" not in result
        # Slash becomes underscore (still secure)
        assert result == "etc_passwd"
        
        result = sanitize_path_component("C:\\Windows\\System32")
        assert "\\" not in result
        assert ":" not in result
    
    def test_null_byte_injection(self):
        """Null byte injection should be neutralized."""
        result = sanitize_path_component("file\x00.txt")
        assert "\x00" not in result
    
    def test_empty_input(self):
        """Empty input should return default."""
        assert sanitize_path_component("") == "default"
        assert sanitize_path_component("   ") == "default"
        assert sanitize_path_component("....") == "default"
    
    def test_length_limit(self):
        """Long inputs should be truncated."""
        long_input = "a" * 500
        result = sanitize_path_component(long_input)
        assert len(result) <= 100
        
        result = sanitize_path_component(long_input, max_length=50)
        assert len(result) <= 50
    
    def test_special_characters(self):
        """Special characters should be replaced with underscores."""
        result = sanitize_path_component("file<>:\"'|?*name")
        assert all(c.isalnum() or c in "_-" for c in result)
    
    def test_unicode_characters(self):
        """Unicode characters should be handled safely."""
        result = sanitize_path_component("файл名前αβγ")
        assert all(c.isalnum() or c in "_-" for c in result)
    
    def test_all_malicious_inputs(self):
        """All known malicious inputs should be safely sanitized."""
        for malicious_input in MALICIOUS_PATH_INPUTS:
            result = sanitize_path_component(malicious_input)
            
            # Core security assertions
            assert "/" not in result, f"Slash in output for: {malicious_input!r}"
            assert "\\" not in result, f"Backslash in output for: {malicious_input!r}"
            assert ".." not in result, f"Parent ref in output for: {malicious_input!r}"
            assert "\x00" not in result, f"Null byte in output for: {malicious_input!r}"
            
            # Should be safe characters only
            assert all(c.isalnum() or c in "_-" for c in result), \
                f"Invalid chars in output for: {malicious_input!r} -> {result!r}"
            
            # Should not be empty
            assert len(result) > 0, f"Empty output for: {malicious_input!r}"
    
    def test_custom_default(self):
        """Custom default value should be used for empty results."""
        result = sanitize_path_component("", default="custom_default")
        assert result == "custom_default"
    
    def test_none_input(self):
        """None input should be handled gracefully."""
        result = sanitize_path_component(None)
        assert result == "default"
    
    def test_non_string_input(self):
        """Non-string inputs should be converted."""
        result = sanitize_path_component(12345)
        assert result == "12345"


class TestValidatePathWithinBase:
    """Tests for validate_path_within_base()"""
    
    def test_valid_path(self):
        """Valid paths within base should return True."""
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            valid_path = base / "subdir" / "file.json"
            assert validate_path_within_base(valid_path, base) is True
    
    def test_path_traversal_detected(self):
        """Path traversal should be detected and raise SecurityError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            # Create a path that escapes the base
            malicious_path = base / ".." / "etc" / "passwd"
            
            with pytest.raises(SecurityError):
                validate_path_within_base(malicious_path, base)
    
    def test_path_traversal_no_raise(self):
        """With raise_on_violation=False, should return False instead of raising."""
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            malicious_path = base / ".." / "etc" / "passwd"
            
            result = validate_path_within_base(
                malicious_path, 
                base, 
                raise_on_violation=False
            )
            assert result is False
    
    def test_symlink_escape(self):
        """Symlink-based escapes should be detected."""
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            # /etc exists on most systems and is outside temp
            malicious_path = Path("/etc/passwd")
            
            with pytest.raises(SecurityError):
                validate_path_within_base(malicious_path, base)


class TestIntegration:
    """Integration tests for the full security flow."""
    
    def test_dynamic_affect_safe_filename(self):
        """Test that DynamicAffectSystem generates safe filenames."""
        with tempfile.TemporaryDirectory() as tmpdir:
            # Import after adding to path
            from nima_core.cognition.dynamic_affect import DynamicAffectSystem
            
            # Try to create with malicious identity_name
            system = DynamicAffectSystem(
                data_dir=Path(tmpdir),
                identity_name="../../etc/passwd"
            )
            
            # The state file should be within data_dir
            assert system.state_file.parent == Path(tmpdir)
            assert ".." not in str(system.state_file)
            assert "/" not in system.identity_name
    
    def test_affect_history_safe_filename(self):
        """Test that AffectHistory generates safe filenames."""
        with tempfile.TemporaryDirectory() as tmpdir:
            from nima_core.cognition.affect_history import AffectHistory
            
            # Try to create with malicious identity_name
            history = AffectHistory(
                persist_dir=Path(tmpdir),
                identity_name="../../etc/passwd"
            )
            
            # The identity_name should be sanitized
            assert ".." not in history.identity_name
            assert "/" not in history.identity_name


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
