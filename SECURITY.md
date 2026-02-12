# Security Review Checklist for NIMA Core

> **Use this checklist before installing NIMA Core in production environments.**

---

## ✅ Pre-Installation Audit

### 1. Verify Package Source
- [ ] Confirm `nima-core` on PyPI matches the GitHub repo: `https://github.com/lilubot/nima-core`
- [ ] Check PyPI package owner is `lilubot` (not a squatted name)
- [ ] Verify version numbers match between PyPI and GitHub releases

**PyPI:** https://pypi.org/project/nima-core/  
**GitHub:** https://github.com/lilubot/nima-core

---

### 2. Inspect Build Artifacts
```bash
# Download and inspect before installing
pip download nima-core --no-deps -d ./nima-inspect
cd nima-inspect
unzip nima-core-*.whl

# Check for unexpected files
cat nima_core-*/METADATA
cat nima_core-*/RECORD | head -50
```

**Look for:**
- [ ] Unexpected binary files (should be pure Python)
- [ ] Post-install scripts (`setup.py` should not make network calls)
- [ ] Hidden imports or obfuscated code

---

### 3. Review Hook Handlers
```bash
# After install, inspect hook code BEFORE enabling
cat ~/.openclaw/hooks/nima-bootstrap/handler.ts
cat ~/.openclaw/hooks/nima-recall/handler.ts
```

**Search for:**
- [ ] `fetch()` or HTTP clients
- [ ] `socket` or network imports
- [ ] Third-party telemetry (Sentry, PostHog, etc.)
- [ ] Unexpected `exec()` or `eval()` calls

**Expected:** The hooks should only:
- Call local Python CLI (`nima-capture`, `nima-recall`, `recall_fast.py`)
- Read/write local SQLite database
- No network activity

---

### 4. Backup OpenClaw Config
```bash
# BEFORE enabling hooks
cp ~/.openclaw/openclaw.json ~/.openclaw/openclaw.json.backup.$(date +%Y%m%d)

# If something goes wrong, restore:
cp ~/.openclaw/openclaw.json.backup.20250212 ~/.openclaw/openclaw.json
openclaw gateway restart
```

---

### 5. Secure File Paths

**NIMA Data Directories:**
| Variable | Default | Recommendation |
|----------|---------|----------------|
| `NIMA_DATA_DIR` | `./nima_data` | ✅ Keep default (local to project) |
| `NIMA_MARKDOWN_DIR` | N/A | ⚠️ DO NOT point at `~` or sensitive dirs |
| `~/.nima/` | Auto-created | ✅ Contains logs and temp files |

**Safe Configuration:**
```bash
# Good: Isolated to project directory
export NIMA_DATA_DIR="./nima_data"
export NIMA_MARKDOWN_DIR="./docs/memory_export"

# Bad: Exposes home directory
export NIMA_MARKDOWN_DIR="~/"  # ❌ Never do this
```

---

### 6. Test in Isolation

**Option A: Docker (Recommended)**
```dockerfile
FROM python:3.11-slim

RUN pip install nima-core
ENV NIMA_DATA_DIR=/tmp/nima_test

# Run tests
RUN python -m pytest /usr/local/lib/python3.11/site-packages/nima_core/test_consciousness_systems.py -v

# Check file writes
RUN ls -la /tmp/nima_test/
RUN ls -la ~/.nima/
```

**Option B: Virtual Machine**
```bash
# Create VM snapshot first
# Install nima-core
# Monitor all file writes: sudo fs_usage -w | grep nima
# Check no network calls: sudo tcpdump -i any -w nima.pcap
```

**What to Verify:**
- [ ] Only writes to declared directories
- [ ] No unexpected network connections
- [ ] No processes spawned beyond Python

---

### 7. Use Kill Switches

**Disable Features (granular control):**
```bash
# Disable V2 features entirely
export NIMA_V2_DISABLED=true

# Disable specific components
export NIMA_AFFECTIVE_CORE=false
export NIMA_PROJECTION=false
export NIMA_SPARSE_RETRIEVAL=false

# Disable consciousness features
export NIMA_CONSCIOUSNESS_ENABLED=false

# Use only basic memory (v1.0 behavior)
export NIMA_V2_ALL=false
```

---

## 🔍 Runtime Monitoring

### Check for Network Activity
```bash
# While running nima-core:
sudo netstat -an | grep ESTABLISHED | grep python
sudo lsof -i | grep nima
```

**Expected:** No network connections (unless using Voyage AI with key set).

### Check File Access
```bash
# Monitor file writes
sudo fs_usage -w | grep -E "(nima|openclaw)"

# Expected writes:
# - ~/.nima/logs/
# - ./nima_data/sessions/
# - ./nima_data/knowledge_graph.db
```

### Check Processes
```bash
ps aux | grep -E "(nima|python)" | grep -v grep

# Expected: Only Python processes
# No unexpected binaries
```

---

## 🚨 Red Flags

**STOP and investigate if you see:**

1. ❌ Network connections to unknown hosts
2. ❌ File writes outside `~/.nima/` and `./nima_data/`
3. ❌ Binary/executable files being created
4. ❌ Encrypted/obfuscated Python code
5. ❌ POST requests to third-party domains
6. ❌ Keys/credentials being exfiltrated

**Report immediately:**
- GitHub: https://github.com/lilubot/nima-core/issues
- PyPI: https://pypi.org/security/

---

## ✅ Production Deployment Checklist

Before deploying to production agents:

- [ ] Package source verified (PyPI ↔ GitHub match)
- [ ] Code audit completed (no network calls, no telemetry)
- [ ] Hooks reviewed (no HTTP clients, local-only)
- [ ] OpenClaw config backed up
- [ ] File paths limited to safe directories
- [ ] Tested in isolated environment
- [ ] Kill switches tested (can disable features)
- [ ] Runtime monitoring in place
- [ ] Incident response plan ready

---

## 📞 Support

**Security Questions:**
- Open issue: https://github.com/lilubot/nima-core/issues
- Review code: All source is open and auditable

**Responsible Disclosure:**
If you find a security vulnerability, please report privately before public disclosure.

---

*This checklist is current as of v1.2.1. Review for each update.*
