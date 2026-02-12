#!/bin/bash
# NIMA Core Security Audit Script
# Run this to verify the package is safe before installing

echo "🔍 NIMA Core Security Audit"
echo "============================"
echo ""

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

PASS=0
FAIL=0

check_pass() {
    echo -e "${GREEN}✓${NC} $1"
    ((PASS++))
}

check_fail() {
    echo -e "${RED}✗${NC} $1"
    ((FAIL++))
}

check_warn() {
    echo -e "${YELLOW}⚠${NC} $1"
}

echo "1. Checking hook handlers for network calls..."
echo "------------------------------------------------"

# Check nima-bootstrap
if grep -q "fetch\|http\|axios\|request\|socket" hooks/nima-bootstrap/handler.ts 2>/dev/null; then
    check_fail "nima-bootstrap: Found network-related code"
else
    check_pass "nima-bootstrap: No network calls detected"
fi

# Check nima-recall
if grep -q "fetch\|http\|axios\|request\|socket" hooks/nima-recall/handler.ts 2>/dev/null; then
    check_fail "nima-recall: Found network-related code"
else
    check_pass "nima-recall: No network calls detected"
fi

echo ""
echo "2. Checking setup.py for network calls..."
echo "-------------------------------------------"

if grep -q "urllib\|requests\|http.client\|socket" setup.py 2>/dev/null; then
    check_fail "setup.py: Found network-related imports"
else
    check_pass "setup.py: No network calls in install"
fi

if grep -q "post_install\|custom_install\|cmdclass" setup.py 2>/dev/null; then
    check_warn "setup.py: Has custom commands (review manually)"
else
    check_pass "setup.py: Standard setuptools only"
fi

echo ""
echo "3. Checking Python source for telemetry..."
echo "--------------------------------------------"

TELEMETRY_PATTERNS="sentry|posthog|segment|mixpanel|amplitude|google.analytics|telemetry|analytics"
TELEMETRY_FOUND=$(find nima_core -name "*.py" -exec grep -l "$TELEMETRY_PATTERNS" {} \; 2>/dev/null | wc -l)

if [ "$TELEMETRY_FOUND" -gt 0 ]; then
    check_fail "Found $TELEMETRY_FOUND files with telemetry patterns"
    find nima_core -name "*.py" -exec grep -l "$TELEMETRY_PATTERNS" {} \; 2>/dev/null | head -5
else
    check_pass "No telemetry/analytics detected"
fi

echo ""
echo "4. Checking for obfuscated code..."
echo "------------------------------------"

OBFUSCATED=$(find nima_core -name "*.py" -exec grep -l "eval\|exec\|__import__\|base64.b64decode\|marshal.loads" {} \; 2>/dev/null | wc -l)

if [ "$OBFUSCATED" -gt 0 ]; then
    check_warn "Found $OBFUSCATED files with potentially obfuscated code (review manually)"
    find nima_core -name "*.py" -exec grep -l "eval\|exec\|__import__" {} \; 2>/dev/null | head -3
else
    check_pass "No obfuscated code patterns detected"
fi

echo ""
echo "5. Verifying file structure..."
echo "--------------------------------"

if [ -f "setup.py" ]; then
    check_pass "setup.py exists"
else
    check_fail "setup.py missing"
fi

if [ -f "SKILL.md" ]; then
    check_pass "SKILL.md exists"
else
    check_fail "SKILL.md missing"
fi

if [ -d "nima_core" ]; then
    check_pass "nima_core package exists"
else
    check_fail "nima_core package missing"
fi

if [ -d "hooks" ]; then
    check_pass "hooks/ directory exists"
else
    check_fail "hooks/ directory missing"
fi

echo ""
echo "6. Checking dependencies..."
echo "-----------------------------"

echo "Dependencies (from setup.py):"
grep -A 10 "install_requires" setup.py | grep -v "^#" | head -10

echo ""
HEAVY_DEPS=$(grep -E "torch|tensorflow|jax" setup.py 2>/dev/null | wc -l)
if [ "$HEAVY_DEPS" -gt 0 ]; then
    check_warn "Heavy ML dependencies detected (PyTorch/etc) - expected but large download"
else
    check_pass "No heavy ML dependencies"
fi

echo ""
echo "============================"
echo "SUMMARY"
echo "============================"
echo -e "${GREEN}Passed:${NC} $PASS"
echo -e "${RED}Failed:${NC} $FAIL"
echo ""

if [ $FAIL -eq 0 ]; then
    echo -e "${GREEN}✓ Security audit PASSED${NC}"
    echo "The package appears safe to install."
    echo ""
    echo "Recommended next steps:"
    echo "  1. Review the full code manually if desired"
    echo "  2. Test in Docker: docker build -f Dockerfile.test ."
    echo "  3. Backup OpenClaw config before enabling hooks"
    exit 0
else
    echo -e "${RED}✗ Security audit FAILED${NC}"
    echo "Review failed checks before installing."
    exit 1
fi
