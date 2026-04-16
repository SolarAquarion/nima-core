#!/bin/bash
# nima-core v4.0.0 Installation Script
# =====================================
#
# Installs nima-core with all security fixes:
# - v3.3.2: 3 HIGH severity fixes (hardcoded creds, DB leak, bare except)
# - v3.3.3: 5 MEDIUM fixes (path traversal, type hints, timeouts, error messages, retry logic)
#
# Usage:
#   ./install.sh                    # Install to ~/.openclaw/workspace/nima-core
#   ./install.sh --update           # Update existing installation
#   ./install.sh --sqlite           # Non-interactive: use SQLite (default)
#   ./install.sh --no-interactive   # Skip all prompts (defaults apply)

set -e

# Defaults
TARGET_DIR="${HOME}/.openclaw/workspace/nima-core"
NIMA_HOME="${NIMA_HOME:-$HOME/.nima}"
UPDATE_MODE=false
BRANCH="release/v4.0.0"
INTERACTIVE=true
DB_BACKEND=""   # empty = prompt; "sqlite" = non-interactive

# Parse arguments
while [[ $# -gt 0 ]]; do
    case $1 in
        --target)
            TARGET_DIR="$2"
            shift 2
            ;;
        --update)
            UPDATE_MODE=true
            shift
            ;;
        --branch)
            BRANCH="$2"
            shift 2
            ;;
        --no-interactive)
            INTERACTIVE=false
            shift
            ;;
        --sqlite)
            DB_BACKEND="sqlite"
            INTERACTIVE=false
            shift
            ;;
        *)
            echo "Unknown option: $1"
            echo "Usage: $0 [--target PATH] [--update] [--branch BRANCH] [--sqlite] [--no-interactive]"
            exit 1
            ;;
    esac
done

# Source existing config to detect previous backend choice
# Safely read NIMA_DB_BACKEND from .env (avoid sourcing arbitrary shell code)
if [ -f "$NIMA_HOME/.env" ]; then
    _env_val=$(grep -E "^NIMA_DB_BACKEND=" "$NIMA_HOME/.env" | tail -1 | cut -d= -f2-)
    [ -n "$_env_val" ] && NIMA_DB_BACKEND="$_env_val"
fi

# Helper: write/update a key in ~/.nima/.env
_set_env_var() {
    local key="$1" val="$2" envfile="$3"
    mkdir -p "$(dirname "$envfile")"
    touch "$envfile"
    if grep -q "^${key}=" "$envfile"; then
        sed -i.bak "s|^${key}=.*|${key}=${val}|" "$envfile" && rm -f "${envfile}.bak"
    else
        echo "${key}=${val}" >> "$envfile"
    fi
}

echo "🔧 nima-core v4.0.0 Installer"
echo "============================="
echo "Target: $TARGET_DIR"
echo "Branch: $BRANCH"
echo ""

# Check for git
if ! command -v git &> /dev/null; then
    echo "❌ git is required but not installed"
    exit 1
fi

# Check for Python 3.10+
if ! command -v python3 &> /dev/null; then
    echo "❌ Python 3 is required but not installed"
    exit 1
fi

PYTHON_VERSION=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    echo "❌ Python 3.10+ required (found $PYTHON_VERSION)"
    exit 1
fi

# Update mode
if [ "$UPDATE_MODE" = true ]; then
    if [ -d "$TARGET_DIR" ]; then
        echo "📦 Updating existing installation..."
        cd "$TARGET_DIR"
        git fetch origin
        git checkout "$BRANCH"
        git pull origin "$BRANCH"
        echo "✅ Updated to $(git rev-parse --short HEAD)"
        
        # Restart gateway if running
        if command -v openclaw &> /dev/null; then
            echo "🔄 Restarting OpenClaw gateway..."
            openclaw gateway restart 2>/dev/null || echo "⚠️  Gateway restart skipped"
        fi
        
        exit 0
    else
        echo "⚠️  No existing installation found at $TARGET_DIR, performing fresh install..."
    fi
fi

# Fresh install
echo "📥 Installing nima-core..."

# Create target directory
mkdir -p "$TARGET_DIR"
cd "$TARGET_DIR"

# Clone or pull
if [ -d ".git" ]; then
    echo "📦 Repository exists, pulling latest..."
    git fetch origin
    git checkout "$BRANCH" 2>/dev/null || git checkout -b "$BRANCH" origin/"$BRANCH"
    git pull origin "$BRANCH"
else
    echo "📦 Cloning repository..."
    git clone https://github.com/lilubot/nima-core.git .
    git checkout "$BRANCH"
fi

# ── Dependency Installation (uv preferred, pip fallback) ──────────────────────
echo ""
echo "📦 Installing Python dependencies..."

if ! command -v uv &> /dev/null; then
    echo "   📥 Installing uv..."
    if curl -LsSf https://astral.sh/uv/install.sh | sh; then
        export PATH="$HOME/.cargo/bin:$HOME/.local/bin:$PATH"
        echo "   ✅ uv installed"
    else
        echo "   ⚠️  uv install failed — falling back to system pip"
        echo "      FIX: curl -LsSf https://astral.sh/uv/install.sh | sh"
    fi
fi

if command -v uv &> /dev/null; then
    echo "🚀 Setting up uv virtual environment..."
    if [ ! -d ".venv" ]; then
        echo "   📦 Creating .venv..."
        uv venv .venv
    fi
    echo "   📦 Installing packages into .venv..."
    uv pip install -e . --quiet 2>/dev/null || {
        echo "   ⚠️  uv pip install -e . failed — retrying with verbose output..."
        if ! uv pip install -e .; then
            echo "   ❌ Failed to install project into uv virtualenv — aborting install."
            exit 1
        fi
    }
    if [ -f "requirements.txt" ]; then
        uv pip install -r requirements.txt --quiet 2>/dev/null || uv pip install -r requirements.txt
    fi
    echo "   ✅ uv environment ready at $(pwd)/.venv"
else
    echo "   ⚠️  uv not available — using system Python..."
    if [ -f "requirements.txt" ]; then
        if python3 -m pip install -r requirements.txt --quiet 2>/dev/null; then
            echo "✅ Python dependencies installed"
        elif python3 -m pip install -r requirements.txt --quiet --break-system-packages 2>/dev/null; then
            echo "✅ Python dependencies installed (--break-system-packages)"
        else
            echo "❌ pip install failed. Please install dependencies manually:"
            echo "   pip install -r requirements.txt"
            echo "   On Debian/Ubuntu: sudo apt-get install python3-numpy python3-scipy python3-pip"
            echo "   On macOS: brew install numpy scipy"
            exit 1
        fi
    else
        echo "⚠️  No requirements.txt found, skipping dependency install"
    fi
fi

# ── Database Backend Selection ────────────────────────────────────────────────
echo ""
echo "🗄️  Database Backend"
echo "━━━━━━━━━━━━━━━━━━━"

_CHOSEN_BACKEND="sqlite"
if [ -n "$DB_BACKEND" ]; then
    echo "   Using backend: $_CHOSEN_BACKEND (--sqlite flag)"
elif [ -n "${NIMA_DB_BACKEND:-}" ]; then
    echo "   Existing backend detected: $_CHOSEN_BACKEND (from $NIMA_HOME/.env)"
else
    echo "   Using SQLite backend (default)"
fi

_set_env_var "NIMA_DB_BACKEND" "$_CHOSEN_BACKEND" "$NIMA_HOME/.env"
echo "   ✅ NIMA_DB_BACKEND=$_CHOSEN_BACKEND written to $NIMA_HOME/.env"
echo ""

# Verify installation
echo ""
echo "🔍 Verifying installation..."

# Check essential files
REQUIRED_FILES=(
    "nima_core/__init__.py"
    "nima_core/cognition/sparse_retrieval.py"
    "nima_core/storage/hybrid_search.py"
    "nima-openclaw-plugin/openclaw.plugin.json"
    "CHANGELOG.md"
    "scripts/doctor.sh"
)

for file in "${REQUIRED_FILES[@]}"; do
    if [ ! -f "$file" ]; then
        echo "❌ Missing required file: $file"
        exit 1
    fi
done

# Check Python syntax
echo "🐍 Verifying Python syntax..."
python3 -m py_compile nima_core/cognition/sparse_retrieval.py || exit 1
python3 -m py_compile nima_core/storage/hybrid_search.py || exit 1

# Make scripts executable
chmod +x install.sh scripts/doctor.sh 2>/dev/null || true

# Check version
VERSION=$(python3 -c "
import re
try:
    content = open('setup.py').read()
    m = re.search(r'version\s*=\s*[\"\']([\d.]+)[\"\']\s*,', content)
    print(m.group(1) if m else '4.0.0')
except Exception:
    print('4.0.0')
" 2>/dev/null)
echo "✅ nima-core v$VERSION installed successfully"

# Deploy unified plugin to extensions directory
EXTENSIONS_DIR="$HOME/.openclaw/extensions"
if [ -d "nima-openclaw-plugin" ]; then
    echo ""
    echo "🔌 Installing nima-openclaw-plugin..."
    mkdir -p "$EXTENSIONS_DIR"
    
    # If nima_core exists in repo, copy it into the plugin for self-contained deployment
    if [ -d "nima_core" ] && [ ! -d "nima-openclaw-plugin/nima_core" ]; then
        cp -r "nima_core" "nima-openclaw-plugin/"
        echo "   📦 Bundled nima_core/ into plugin"
    fi
    
    cp -r "nima-openclaw-plugin" "$EXTENSIONS_DIR/"
    echo "   ✅ nima-openclaw-plugin"
    echo "✅ Plugin installed to $EXTENSIONS_DIR"
fi

# Run doctor.sh to verify everything
echo ""
echo "🩺 Running full health check..."
bash scripts/doctor.sh 2>&1 | tail -20

# Post-install
echo ""
echo "🎉 Installation complete!"
echo ""
echo "Verify with:"
echo "  bash scripts/doctor.sh  # Full diagnostic"
echo ""
echo "Next steps:"
echo "  1. Verify: bash scripts/doctor.sh"
echo "  2. Configure cron jobs (see INSTALL.md)"
echo "  3. Rebuild VSA: python3 nima_core/cognition/sparse_retrieval.py --rebuild"
echo "  4. Restart OpenClaw: openclaw gateway restart"
echo ""
echo "Security fixes included:"
echo "  ✓ v3.3.2: Hardcoded credentials, DB leak, bare except"
echo "  ✓ v3.3.3: Path traversal, type hints, timeouts, error messages, retry logic, process guard"
