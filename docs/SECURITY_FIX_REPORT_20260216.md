# NIMA Core Security Fix Report
**Date:** 2026-02-16  
**Auditor:** Security Audit Team  
**Branch:** fix/migration-security-v2

---

## Executive Summary

Three critical/high severity injection vulnerabilities have been **FIXED** in NIMA Core:

| Vulnerability | CVSS | Status | Fix |
|--------------|------|--------|-----|
| LadybugDB Cypher Injection | 9.8 | ✅ FIXED | Parameterized queries |
| FTS5 NEAR Operator Injection | 9.1 | ✅ FIXED | Operator blocklist |
| Unicode Bypass | 7.6 | ✅ FIXED | NFKC normalization |

**All 14 security tests pass.** Exploits no longer work.

---

## Vulnerability Details & Fixes

### 1. LadybugDB Cypher Injection (CVSS 9.8) - CRITICAL

**Location:** `nima-core/openclaw_hooks/nima-recall-live/ladybug_recall.py`

**Vulnerable Functions:**
- `text_search()` - line ~60
- `who_search()` - line ~110
- `vector_search()` - line ~80
- `get_related()` - line ~160

**Original Vulnerable Code:**
```python
safe_query = query.replace("'", "\\'")
result = conn.execute(f"""
    MATCH (n:MemoryNode)
    WHERE (n.text CONTAINS '{safe_query}' OR n.summary CONTAINS '{safe_query}')
    ...
""")
```

**Attack Payload:**
```
test' OR n.text CONTAINS 'password' OR '1'='1
```

**Impact:** Complete memory exfiltration. Attacker could extract all stored memories including sensitive data.

**Fix Applied:**
```python
result = conn.execute("""
    MATCH (n:MemoryNode)
    WHERE (n.text CONTAINS $query OR n.summary CONTAINS $query)
    ...
""", {"query": query, "min_ts": min_timestamp, "result_limit": limit})
```

**Defense:** Parameterized queries ensure user input is treated as literal data, never as executable Cypher code.

---

### 2. FTS5 NEAR Operator Injection (CVSS 9.1) - CRITICAL

**Location:** `nima-core/openclaw_hooks/nima-recall-live/lazy_recall.py`

**Vulnerable Function:** `sanitize_fts5_query()`

**Original Vulnerable Code:**
```python
def sanitize_fts5_query(text: str) -> str:
    cleaned = re.sub(r'[()\{\}\[\]"\'\*\^\-\+:\~\?,\.!]', ' ', text)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned
```

**Attack Payload:**
```
test NEAR/5 password
password NOT heartbeat
secret AND api_key OR token
```

**Impact:** 
- DoS via expensive NEAR queries
- Query logic manipulation
- Data exfiltration via boolean operators

**Fix Applied:**
```python
def sanitize_fts5_query(text: str) -> str:
    # Block dangerous FTS5 operators
    cleaned = re.sub(r'\bNEAR\b', '', text, flags=re.IGNORECASE)
    cleaned = re.sub(r'\bNEAR/\d+\b', '', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\bNOT\b', '', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\bAND\b', '', cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r'\bOR\b', '', cleaned, flags=re.IGNORECASE)
    # Remove special characters
    cleaned = re.sub(r'[()\{\}\[\]"\'\*\^\-\+:\~\?,\.!]', ' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    return cleaned
```

**Defense:** Explicit blocklist of dangerous FTS5 operators.

---

### 3. Unicode Normalization Bypass (CVSS 7.6) - HIGH

**Location:** `nima-core/openclaw_hooks/nima-memory/index.js`

**Vulnerable Functions:**
- `cleanInputText()`
- `truncateText()`

**Original Vulnerable Code:**
```javascript
function cleanInputText(text) {
  if (!text || typeof text !== "string") return "";
  let cleaned = text;  // No normalization!
  // ...
}
```

**Attack Payload:**
Using fullwidth apostrophe (U+FF07) to bypass sanitization:
```
test＇ OR n.text CONTAINS ＇password＇
```

**Impact:** Stored prompt injection. Malicious Unicode in memories could affect future agent behavior.

**Fix Applied:**
```javascript
function cleanInputText(text) {
  if (!text || typeof text !== "string") return "";
  // SECURITY FIX: Unicode normalization prevents bypass
  let cleaned = text.normalize('NFKC');
  // ...
}

function truncateText(text, maxLen) {
  if (!text) return "";
  const normalized = typeof text === 'string' ? text.normalize('NFKC') : String(text);
  // ...
}
```

**Defense:** NFKC normalization converts fullwidth characters to ASCII equivalents before any processing.

---

## Test Suite

Created comprehensive security test suite: `tests/test_security_injections.py`

### Test Results:
```
tests/test_security_injections.py::TestCypherInjectionPrevention::test_node_id_injection_blocked PASSED
tests/test_security_injections.py::TestCypherInjectionPrevention::test_single_quote_injection_blocked PASSED
tests/test_security_injections.py::TestCypherInjectionPrevention::test_who_injection_blocked PASSED
tests/test_security_injections.py::TestFTS5InjectionPrevention::test_boolean_operators_blocked PASSED
tests/test_security_injections.py::TestFTS5InjectionPrevention::test_case_insensitive_near_blocked PASSED
tests/test_security_injections.py::TestFTS5InjectionPrevention::test_near_operator_blocked PASSED
tests/test_security_injections.py::TestFTS5InjectionPrevention::test_near_with_distance_blocked PASSED
tests/test_security_injections.py::TestFTS5InjectionPrevention::test_not_operator_blocked PASSED
tests/test_security_injections.py::TestFTS5InjectionPrevention::test_special_chars_removed PASSED
tests/test_security_injections.py::TestUnicodeBypassPrevention::test_fullwidth_apostrophe_normalized PASSED
tests/test_security_injections.py::TestUnicodeBypassPrevention::test_fullwidth_equals_normalized PASSED
tests/test_security_injections.py::TestUnicodeBypassPrevention::test_homoglyph_attack_normalized PASSED
tests/test_security_injections.py::TestUnicodeBypassPrevention::test_mixed_injection_normalized PASSED
tests/test_security_injections.py::TestIntegrationSecurity::test_end_to_end_injection_blocked PASSED

============================== 14 passed in 0.01s ==============================
```

---

## Defense in Depth

The fixes implement multiple layers of protection:

1. **Input Normalization** (Unicode NFKC) - First line of defense
2. **Query Parameterization** - Prevents injection regardless of input
3. **Operator Blocklist** - Explicit deny list for dangerous FTS5 operators
4. **Type Validation** - node_id and embedding arrays validated before use

---

## Verification Steps

To verify fixes are working:

```bash
# Run security test suite
cd nima-core
python3 -m pytest tests/test_security_injections.py -v

# Attempt original exploits (should fail)
python3 -c "
from openclaw_hooks.nima-recall-live.lazy_recall import sanitize_fts5_query
result = sanitize_fts5_query(\"test NEAR password\")
assert 'NEAR' not in result.upper()
print('✅ NEAR operator blocked')
"
```

---

## Recommendations

1. **CVE Assignment** - Request CVEs for these vulnerabilities
2. **Disclosure Timeline** - Coordinate responsible disclosure
3. **Dependency Audit** - Review other SQL/Cypher query locations
4. **CI Integration** - Add security tests to CI pipeline

---

## Files Changed

| File | Change |
|------|--------|
| `openclaw_hooks/nima-recall-live/ladybug_recall.py` | Parameterized all Cypher queries |
| `openclaw_hooks/nima-recall-live/lazy_recall.py` | Added FTS5 operator blocklist |
| `openclaw_hooks/nima-memory/index.js` | Added Unicode normalization |
| `tests/test_security_injections.py` | New security test suite (14 tests) |

---

## Commit

```
fix(security): parameterize Cypher queries to prevent injection (CVSS 9.8)

Commit: a61d698
Branch: fix/migration-security-v2
```

---

**Status: COMPLETE** ✅  
All P0 vulnerabilities fixed and verified.
