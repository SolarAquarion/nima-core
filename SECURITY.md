# Security Policy

## Overview

NIMA Core uses SQLite as its sole storage backend, with optional extensions (sqlean, sqlite_vec). All database access uses parameterized queries to prevent SQL injection. This document outlines security practices and how to report vulnerabilities.

## SQL Injection Defense

All queries use parameterized placeholders (`?`). No user-controlled strings are interpolated directly into SQL.

```python
# CORRECT — parameterized query
cursor.execute("SELECT * FROM memory_nodes WHERE who = ?", (user_input,))

# WRONG — string interpolation (never do this)
cursor.execute(f"SELECT * FROM memory_nodes WHERE who = '{user_input}'")
```

### Input Validation

- Memory layer names are validated against a whitelist before use
- Numeric parameters (hours, limits) are cast to `int` with range checks
- Session keys and conversation IDs are validated as non-empty strings

## SQLite Extension Safety

NIMA optionally loads two SQLite extensions:

| Extension | Purpose | Risk Mitigation |
|-----------|---------|-----------------|
| **sqlean** | Enhanced SQL functions | Loaded from pip-installed package only |
| **sqlite_vec** | Native vector search | Loaded from pip-installed package only |

Extensions are loaded via `conn.enable_load_extension(True)` only during initialization, then disabled. No user-controlled extension paths are accepted.

## Data Integrity

### Atomic Writes

- All multi-statement operations use explicit transactions
- WAL (Write-Ahead Logging) mode is enabled for concurrent read access
- Connection pooling prevents lock contention (up to 5 connections)

### HMAC Integrity Verification

Memory entries can be signed with HMAC-SHA256 to detect tampering:
- Signatures cover text content, timestamps, and metadata
- Verification runs during recall to flag corrupted entries

## Path Traversal Protection

`hybrid_search.py` and other file-accessing modules validate paths:
- Database paths are resolved to absolute paths and checked against `NIMA_HOME`
- No user-controlled input is used to construct file paths
- All file operations use `os.path.realpath()` to resolve symlinks

## Database Configuration

- Database files are created with user-only permissions (`0600`)
- WAL mode enabled by default for safe concurrent access
- `PRAGMA journal_mode=WAL` and `PRAGMA synchronous=NORMAL` set at connection time

## Reporting Security Vulnerabilities

**DO NOT open a public GitHub issue.**

Report security vulnerabilities privately:

1. **Email:** Send details to the project maintainers (see `pyproject.toml`)
2. **Include:**
   - Description of the vulnerability
   - Steps to reproduce
   - Potential impact
   - Suggested fix (if available)

### What to Expect

- **Acknowledgment** within 48 hours
- **Assessment** within 7 days
- **Fix timeline** communicated based on severity
- **Credit** in release notes (if desired)

### Severity Levels

| Severity | Examples |
|----------|----------|
| **Critical** | Remote code execution, data exfiltration, authentication bypass |
| **High** | SQL injection, privilege escalation, denial of service |
| **Medium** | Information disclosure, input validation bypass |
| **Low** | Best practice violations, minor information leaks |

## Security Best Practices

1. **Parameterized queries everywhere** -- never interpolate user input into SQL
2. **Input validation at entry points** -- validate before use, not after
3. **Principle of least privilege** -- minimal database permissions
4. **Fail securely** -- on validation failure, reject the request
5. **Extension loading** -- only from trusted pip packages, disabled after init

## References

- **OWASP Injection Prevention:** [https://cheatsheetseries.owasp.org/cheatsheets/Injection_Prevention_Cheat_Sheet.html](https://cheatsheetseries.owasp.org/cheatsheets/Injection_Prevention_Cheat_Sheet.html)
- **SQLite Security:** [https://www.sqlite.org/security.html](https://www.sqlite.org/security.html)

---

**Last Updated:** 2026-04-04
**Security Review Required:** When adding new SQL queries or modifying database access patterns
