# Path Injection Vulnerability Fix (CVSS 5.5)

**Date:** 2026-02-16  
**Severity:** MEDIUM (CVSS 5.5)  
**Status:** ✅ FIXED

## Summary

Path traversal vulnerability where user-controlled strings (`identity_name`, `session_key`, `conversation_id`) were used directly in file paths, allowing potential writes outside the intended directory.

## Attack Vector

```python
# VULNERABLE CODE (before fix)
temp_file = f"/tmp/nima_{session_key}.json"  # session_key from user

# Attack: session_key = "../../etc/passwd"
# Result: writes to /tmp/../etc/passwd → /etc/passwd
```

## Files Fixed

### Python

| File | Location | Fix Applied |
|------|----------|-------------|
| `nima_core/cognition/dynamic_affect.py` | Line 177 | Added `sanitize_path_component(identity_name)` |
| `nima_core/cognition/affect_history.py` | Line 107 | Already had `_sanitize_filename()` ✅ |

### JavaScript

| File | Location | Fix Applied |
|------|----------|-------------|
| `openclaw_hooks/nima-affect/index.js` | `getStatePath()` | Added `sanitizePathComponent()` for both `identityName` and `conversationId` |
| `openclaw_hooks/nima-memory/index.js` | `readAffectState()` | Added `sanitizePathComponent()` for both params |
| `openclaw_hooks/nima-recall-live/index.js` | `applyAffectBleed()` | Added `sanitizePathComponent()` for both params |

## New Security Module

Created shared sanitization utility at `nima_core/security/path_utils.py`:

```python
from nima_core.security import sanitize_path_component, validate_path_within_base

# Sanitize user input before using in file paths
safe_name = sanitize_path_component(user_input)  # "../../etc/passwd" → "etc_passwd"

# Defense-in-depth: validate final path is within base directory
validate_path_within_base(final_path, base_dir)  # Raises SecurityError if escaped
```

### Sanitization Rules

1. Replace `/` and `\\` with `_`
2. Remove `..` (parent directory references)
3. Keep only alphanumeric, dash, underscore: `[a-zA-Z0-9_-]`
4. Collapse multiple underscores
5. Remove leading/trailing underscores
6. Return "default" if result is empty
7. Truncate to max length (default 100)

## Tests

Created `tests/test_path_security.py` with 20 test cases covering:

- Basic path traversal (`../../etc/passwd`)
- Complex nested traversal (`test/../../../root`)
- Windows-style paths (`..\\..\\windows\\system32`)
- Absolute paths (`/etc/passwd`, `C:\\Windows`)
- Null byte injection (`file\x00.txt`)
- Empty/whitespace inputs
- Unicode characters
- All known malicious patterns (14 attack vectors)
- Integration tests with `DynamicAffectSystem` and `AffectHistory`

Run tests:
```bash
cd nima-core
pytest tests/test_path_security.py -v
```

## Best Practices for Temp File Handling

1. **Always sanitize** user input before using in file paths
2. **Use `sanitize_path_component()`** from `nima_core.security`
3. **Validate final path** with `validate_path_within_base()`
4. **Never trust** `identity_name`, `session_key`, `conversation_id`, etc.

### Example (Python)

```python
from nima_core.security import sanitize_path_component, validate_path_within_base
from pathlib import Path
import tempfile

def create_session_file(session_key: str, data: dict) -> Path:
    # 1. Sanitize user input
    safe_key = sanitize_path_component(session_key)
    
    # 2. Build path
    base_dir = Path(tempfile.gettempdir()) / "nima"
    base_dir.mkdir(exist_ok=True)
    file_path = base_dir / f"session_{safe_key}.json"
    
    # 3. Defense-in-depth validation
    validate_path_within_base(file_path, base_dir)
    
    # 4. Safe to write
    file_path.write_text(json.dumps(data))
    return file_path
```

### Example (JavaScript)

```javascript
function sanitizePathComponent(name, maxLength = 100) {
  if (typeof name !== "string") {
    name = name != null ? String(name) : "";
  }
  name = name.replace(/\//g, "_").replace(/\\/g, "_").replace(/\.\./g, "");
  name = name.replace(/[^a-zA-Z0-9_-]/g, "_");
  name = name.replace(/_+/g, "_");
  name = name.replace(/^_+|_+$/g, "");
  if (!name) name = "default";
  if (name.length > maxLength) name = name.slice(0, maxLength);
  return name;
}

// Usage
const safeId = sanitizePathComponent(userInput, 64);
const filePath = join(baseDir, `file_${safeId}.json`);
```

## Audit Checklist

When reviewing code for path injection:

- [ ] Is `identity_name` sanitized before file path construction?
- [ ] Is `session_key` sanitized before file path construction?
- [ ] Is `conversation_id` sanitized before file path construction?
- [ ] Are any other user-controlled strings used in paths?
- [ ] Is `validate_path_within_base()` used as defense-in-depth?

## References

- CWE-22: Improper Limitation of a Pathname to a Restricted Directory
- OWASP Path Traversal: https://owasp.org/www-community/attacks/Path_Traversal
