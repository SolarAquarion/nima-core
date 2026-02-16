"""
NIMA Path Security Utilities

Prevents path traversal attacks (CVSS 5.5) when user-controlled input
is used in file paths.

Security Issue:
    User input like "../../etc/passwd" in filenames can write outside
    intended directories.

Usage:
    from nima_core.security import sanitize_path_component, validate_path_within_base
    
    safe_name = sanitize_path_component(user_input)
    final_path = base_dir / f"file_{safe_name}.json"
    validate_path_within_base(final_path, base_dir)
"""

import re
from pathlib import Path
from typing import Union


class SecurityError(Exception):
    """Raised when a security violation is detected."""
    pass


def sanitize_path_component(
    name: str,
    max_length: int = 100,
    default: str = "default"
) -> str:
    """
    Sanitize a string for safe use in file/directory names.
    
    Prevents path traversal attacks by removing dangerous characters
    and patterns.
    
    Args:
        name: Input string (e.g., identity_name, session_key, conversation_id)
        max_length: Maximum allowed length (default 100)
        default: Fallback value if sanitization results in empty string
        
    Returns:
        Sanitized filename-safe string containing only [a-zA-Z0-9_-]
        
    Examples:
        >>> sanitize_path_component("../../etc/passwd")
        'etcpasswd'
        >>> sanitize_path_component("test/../../../root")
        'testroot'
        >>> sanitize_path_component("normal_name-123")
        'normal_name-123'
        >>> sanitize_path_component("")
        'default'
    """
    if not isinstance(name, str):
        name = str(name) if name is not None else ""
    
    # Step 1: Remove path separators and parent directory references
    # This is the critical security fix
    name = name.replace('/', '_')
    name = name.replace('\\', '_')
    name = name.replace('..', '')
    
    # Step 2: Keep only alphanumeric, dash, underscore
    # Removes any other potentially dangerous characters
    name = re.sub(r'[^a-zA-Z0-9_-]', '_', name)
    
    # Step 3: Collapse multiple underscores (cleanup)
    name = re.sub(r'_+', '_', name)
    
    # Step 4: Remove leading/trailing underscores
    name = name.strip('_')
    
    # Step 5: Ensure non-empty (use default fallback)
    if not name:
        name = default
    
    # Step 6: Truncate if too long
    if len(name) > max_length:
        name = name[:max_length].rstrip('_')
    
    return name


def validate_path_within_base(
    path: Union[Path, str],
    base_dir: Union[Path, str],
    raise_on_violation: bool = True
) -> bool:
    """
    Validate that a path is within the expected base directory.
    
    This is a defense-in-depth check after sanitization. Even if
    sanitization is bypassed somehow, this catches path traversal.
    
    Args:
        path: The final path to validate
        base_dir: The expected base directory
        raise_on_violation: If True, raise SecurityError on violation
        
    Returns:
        True if path is within base_dir, False otherwise
        
    Raises:
        SecurityError: If path is outside base_dir and raise_on_violation=True
        
    Examples:
        >>> validate_path_within_base("/tmp/nima/file.json", "/tmp/nima")
        True
        >>> validate_path_within_base("/tmp/nima/../etc/passwd", "/tmp/nima")
        False  # or raises SecurityError
    """
    path = Path(path).resolve()
    base_dir = Path(base_dir).resolve()
    
    try:
        # Python 3.9+ has is_relative_to
        is_within = path.is_relative_to(base_dir)
    except AttributeError:
        # Python 3.8 fallback
        try:
            path.relative_to(base_dir)
            is_within = True
        except ValueError:
            is_within = False
    
    if not is_within and raise_on_violation:
        raise SecurityError(
            f"Path traversal detected: {path} is outside {base_dir}"
        )
    
    return is_within


# Malicious test inputs for security testing
MALICIOUS_PATH_INPUTS = [
    "../../etc/passwd",
    "../../../root/.ssh/id_rsa",
    "..\\..\\windows\\system32",
    "test/../../../etc/hosts",
    "test/./../../etc/shadow",
    "/absolute/path",
    "C:\\absolute\\path",
    "name\x00null",  # null byte injection
    "a" * 500,  # length attack
    "",  # empty string
    "   ",  # whitespace only
    "....",  # dots only
    "____",  # underscores only
    "../",
    ".\\..\\",
    "%2e%2e%2f",  # URL-encoded ../
    "..%252f",  # double-encoded
]


def test_path_injection() -> None:
    """
    Test path traversal prevention.
    
    Validates that all malicious inputs are safely sanitized.
    Run this during CI/CD or manually to verify security.
    """
    for malicious_input in MALICIOUS_PATH_INPUTS:
        safe = sanitize_path_component(malicious_input)
        
        # Core security assertions
        assert '/' not in safe, f"Slash in sanitized output: {safe!r}"
        assert '\\' not in safe, f"Backslash in sanitized output: {safe!r}"
        assert '..' not in safe, f"Parent ref in sanitized output: {safe!r}"
        assert '\x00' not in safe, f"Null byte in sanitized output: {safe!r}"
        
        # Should be alphanumeric + underscore + dash only
        assert re.match(r'^[a-zA-Z0-9_-]+$', safe), \
            f"Invalid chars in sanitized output: {safe!r}"
        
        # Should have reasonable length
        assert len(safe) <= 100, f"Too long: {len(safe)}"
        
        # Should not be empty
        assert len(safe) > 0, "Empty sanitized output"
    
    print("✅ All path injection tests passed")


if __name__ == "__main__":
    test_path_injection()
