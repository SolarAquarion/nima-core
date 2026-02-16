#!/usr/bin/env python3
"""
Comprehensive fixes for affect_history.py security issues.

Issues fixed:
1. Path traversal vulnerability via identity_name
2. Temp file leaks without cleanup
3. Exception type correction (already applied)
"""

import re

def sanitize_filename(name: str, max_length: int = 100) -> str:
    """
    Sanitize a string for safe use in filenames.
    
    Prevents:
    - Path traversal attacks (../, ..\)
    - Special characters that could cause issues
    - Names that are too long
    
    Args:
        name: Input string
        max_length: Maximum allowed length
        
    Returns:
        Sanitized filename-safe string
    """
    # Remove any path separators and parent directory references
    name = name.replace('/', '_').replace('\\', '_').replace('..', '')
    
    # Remove or replace special characters (keep alphanumeric, dash, underscore)
    name = re.sub(r'[^a-zA-Z0-9_-]', '_', name)
    
    # Collapse multiple underscores
    name = re.sub(r'_+', '_', name)
    
    # Remove leading/trailing underscores
    name = name.strip('_')
    
    # Ensure non-empty (fallback to 'default')
    if not name:
        name = 'default'
    
    # Truncate if too long
    if len(name) > max_length:
        name = name[:max_length]
    
    return name


# Add this method to AffectHistory class
SANITIZE_METHOD = '''
    @staticmethod
    def _sanitize_filename(name: str, max_length: int = 100) -> str:
        """
        Sanitize a string for safe use in filenames.
        
        Prevents path traversal attacks and special character issues.
        """
        import re
        # Remove path separators and parent directory references
        name = name.replace('/', '_').replace('\\\\', '_').replace('..', '')
        # Keep only alphanumeric, dash, underscore
        name = re.sub(r'[^a-zA-Z0-9_-]', '_', name)
        # Collapse multiple underscores
        name = re.sub(r'_+', '_', name)
        # Remove leading/trailing underscores
        name = name.strip('_')
        # Ensure non-empty
        if not name:
            name = 'default'
        # Truncate if needed
        if len(name) > max_length:
            name = name[:max_length]
        return name
'''

# In __init__, change this line:
# self.identity_name = identity_name
# TO:
# self.identity_name = self._sanitize_filename(identity_name)

# In _save method, replace the atomic write section with:
SAVE_METHOD_FIX = '''
            # Atomic write with proper cleanup
            import tempfile
            temp_path = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode='w', 
                    dir=self.persist_dir, 
                    delete=False,
                    suffix='.json'
                ) as f:
                    json.dump(data, f, indent=2)
                    temp_path = Path(f.name)
                # Atomic rename
                temp_path.replace(path)
                temp_path = None  # Successfully moved, don't delete
            finally:
                # Clean up temp file if rename failed
                if temp_path and temp_path.exists():
                    try:
                        temp_path.unlink()
                    except OSError:
                        pass  # Best effort cleanup
'''

print("Fix patterns generated. Apply manually or via script.")
