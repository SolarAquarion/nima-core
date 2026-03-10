#!/bin/bash
# nima-core Update Script
# =======================
#
# Updates existing nima-core installation to latest v3.3.3
#
# Usage:
#   ./update.sh                     # Update to latest release/v3.3.3
#   ./update.sh --force             # Force update (discard local changes)
#   ./update.sh --branch main       # Update from different branch

set -e

TARGET_DIR="${HOME}/.nima/repo"
FORCE=false
BRANCH="release/v3.3.3"

# Parse arguments
while [[ $# -gt 0 ]]; do
    case $1 in
        --force)
            FORCE=true
            shift
            ;;
        --branch)
            BRANCH="$2"
            shift 2
            ;;
        --target)
            TARGET_DIR="$2"
            shift 2
            ;;
        *)
            echo "Usage: $0 [--force] [--branch BRANCH] [--target PATH]"
            exit 1
            ;;
    esac
done

echo "🔄 nima-core Updater"
echo "===================="
echo "Target: $TARGET_DIR"
echo "Branch: $BRANCH"
echo ""

# Check installation exists
if [ ! -d "$TARGET_DIR/.git" ]; then
    echo "❌ No nima-core installation found at $TARGET_DIR"
    echo "Run ./install.sh first"
    exit 1
fi

cd "$TARGET_DIR"

# Get current version
CURRENT=$(git rev-parse --short HEAD 2>/dev/null || echo "unknown")
echo "Current: $CURRENT"

# Update
if [ "$FORCE" = true ]; then
    echo "⚠️  Forcing update (discarding local changes)..."
    git fetch origin
    git checkout "$BRANCH"
    git reset --hard origin/"$BRANCH"
    git clean -fd
else
    echo "📦 Pulling latest changes..."
    git fetch origin
    git checkout "$BRANCH"
    git pull origin "$BRANCH"
fi

# Get new version
NEW=$(git rev-parse --short HEAD)
echo "Updated: $NEW"

# Verify
echo ""
echo "🔍 Verifying update..."
python3 -m py_compile nima_core/storage/hybrid_search.py || exit 1
python3 -m py_compile nima_core/cognition/sparse_retrieval.py || exit 1
python3 -m py_compile openclaw_hooks/nima-recall-live/lazy_recall.py || exit 1
python3 -m py_compile nima_core/scripts/migrate_themes.py || exit 1

# Run doctor.sh to verify everything is working
echo ""
echo "🩺 Running full health check..."
./doctor.sh 2>&1 | grep -E "✅|❌|⚠️" | tail -15

# Restart gateway
if command -v openclaw &> /dev/null; then
    echo ""
    echo "🔄 Restarting OpenClaw gateway..."
    openclaw gateway restart 2>/dev/null || echo "⚠️  Please restart manually: openclaw gateway restart"
fi

echo ""
echo "✅ Update complete! nima-core v3.3.3"
echo ""
echo "Run ./doctor.sh anytime to check system health"
echo "Security fixes:"
echo "  ✓ v3.3.2: Hardcoded credentials, DB leak, bare except"
echo "  ✓ v3.3.3: Path traversal, type hints, timeouts, error messages, retry logic, process guard"
