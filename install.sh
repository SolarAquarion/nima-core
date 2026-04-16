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
if (( $(echo "$PYTHON_VERSION < 3.10" | bc -l) )); then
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

# Install Python dependencies
echo ""
echo "📦 Installing Python dependencies..."

# Detect Arch Linux — pacman-managed Python blocks pip by default (PEP 668)
_is_arch=0
{ [ -f /etc/arch-release ] || command -v pacman >/dev/null 2>&1; } && _is_arch=1

if [ -f "requirements.txt" ]; then
    _pip_ok=0

    # 1. Plain pip (works on most distros and inside active venvs)
    if python3 -m pip install -r requirements.txt --quiet 2>/dev/null; then
        echo "✅ Python dependencies installed"
        _pip_ok=1
    fi

    # 2. --break-system-packages (Debian/Ubuntu with PEP 668 soft-block)
    if [ $_pip_ok -eq 0 ]; then
        if python3 -m pip install -r requirements.txt --quiet --break-system-packages 2>/dev/null; then
            echo "✅ Python dependencies installed (--break-system-packages)"
            _pip_ok=1
        fi
    fi

    # 3. Virtualenv fallback — works everywhere including Arch Linux where
    #    pacman owns the system Python and pip is intentionally blocked.
    if [ $_pip_ok -eq 0 ]; then
        echo "   System pip blocked (PEP 668). Trying virtualenv fallback..."
        _venv_dir="$TARGET_DIR/.venv"
        if python3 -m venv "$_venv_dir" 2>/dev/null && \
           "$_venv_dir/bin/pip" install -r requirements.txt --quiet 2>/dev/null; then
            echo "✅ Python dependencies installed in virtualenv: $_venv_dir"
            echo "   To activate manually: source $_venv_dir/bin/activate"
            export PATH="$_venv_dir/bin:$PATH"
            _pip_ok=1
        fi
    fi

    if [ $_pip_ok -eq 0 ]; then
        echo "❌ pip install failed. Please install dependencies manually:"
        echo ""
        if [ $_is_arch -eq 1 ]; then
            echo "   Arch Linux detected. Recommended options:"
            echo ""
            echo "   a) Virtual environment (works without AUR):"
            echo "      python3 -m venv $TARGET_DIR/.venv"
            echo "      source $TARGET_DIR/.venv/bin/activate"
            echo "      pip install -r requirements.txt"
            echo ""
            echo "   b) AUR packages (community-maintained):"
            echo "      yay -S python-numpy python-scipy"
            echo "      Then retry: pip install -r requirements.txt"
        else
            echo "   pip install -r requirements.txt"
            echo "   On Debian/Ubuntu: sudo apt-get install python3-numpy python3-scipy python3-pip"
            echo "   On macOS: brew install numpy scipy"
        fi
        exit 1
    fi
else
    echo "⚠️  No requirements.txt found, skipping dependency install"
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
    "doctor.sh"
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
chmod +x install.sh upgrade.sh 2>/dev/null

# Check version
VERSION=$(grep -oP 'version.*?=.*?"\K[^"]+' setup.py 2>/dev/null || echo "4.0.0")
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
./doctor.sh 2>&1 | tail -20

# Post-install
echo ""
echo "🎉 Installation complete!"
echo ""
echo "Verify with:"
echo "  ./doctor.sh  # Full diagnostic"
echo ""
echo "Next steps:"
echo "  1. Run doctor.sh to verify installation"
echo "  3. Rebuild VSA: python3 nima_core/cognition/sparse_retrieval.py --rebuild"
echo "  4. Restart OpenClaw: openclaw gateway restart"
echo ""
echo "Security fixes included:"
echo "  ✓ v3.3.2: Hardcoded credentials, DB leak, bare except"
echo "  ✓ v3.3.3: Path traversal, type hints, timeouts, error messages, retry logic, process guard"
