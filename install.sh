#!/bin/bash
# nima-core v4.0.2 Installation Script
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

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Defaults
TARGET_DIR="${HOME}/.openclaw/workspace/nima-core"
NIMA_HOME="${NIMA_HOME:-$HOME/.nima}"
UPDATE_MODE=false
BRANCH="main"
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
# Uses grep+mv instead of sed to avoid misinterpreting & \ | in values.
_set_env_var() {
    local key="$1" val="$2" envfile="$3"
    mkdir -p "$(dirname "$envfile")"
    touch "$envfile"
    local tmp="${envfile}.tmp.$$"
    # Escape single quotes then wrap in single quotes for safe shell sourcing
    local qval
    qval="'${val//\'/\'\\\'\'}'"
    grep -v "^${key}=" "$envfile" > "$tmp" 2>/dev/null || true
    echo "${key}=${qval}" >> "$tmp"
    mv "$tmp" "$envfile"
}

# Helper: read an existing value from ~/.nima/.env (returns empty if not set)
_read_env_var() {
    local key="$1" envfile="$2"
    [ -f "$envfile" ] || { echo ""; return; }
    grep -E "^${key}=" "$envfile" 2>/dev/null | tail -1 | cut -d= -f2- | sed "s/^['\"]//;s/['\"]$//"
}

echo "🔧 nima-core v4.0.2 Installer"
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

# ── Interactive Environment Wizard ────────────────────────────────────────────
if [ "$INTERACTIVE" = true ]; then
    echo "🔧 Environment Configuration"
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo "   Configuring $NIMA_HOME/.env — press Enter to keep existing/default values."
    echo ""

    ENV_FILE="$NIMA_HOME/.env"

    # ─────────────────────────────────────────────────────────────────────────
    # 1. Identity
    # ─────────────────────────────────────────────────────────────────────────
    echo "── Identity ─────────────────────────────────────────────────────────────────"
    _CURRENT=$(_read_env_var "NIMA_BOT_NAME" "$ENV_FILE")
    if [ -n "$_CURRENT" ]; then
        echo "   ✅ NIMA_BOT_NAME already set: $_CURRENT"
    else
        echo "   Bot name: shown in memory attribution, logging, and affect identity."
        printf "   NIMA_BOT_NAME [nima]: "
        read -r _INPUT
        _INPUT="${_INPUT:-nima}"
        _set_env_var "NIMA_BOT_NAME" "$_INPUT" "$ENV_FILE"
        echo "   ✅ NIMA_BOT_NAME=$_INPUT"
    fi
    echo ""

    # ─────────────────────────────────────────────────────────────────────────
    # 2. LLM — main model (enrichment, precognition, pruning)
    # ─────────────────────────────────────────────────────────────────────────
    echo "── LLM (enrichment, precognition, summarization) ────────────────────────────"
    echo "   NIMA uses an LLM to enrich memories, run precognition, and prune stale"
    echo "   content. Supported providers: openai | anthropic | custom (OpenAI-compat)."
    echo ""
    _CURRENT_KEY=$(_read_env_var "NIMA_LLM_API_KEY" "$ENV_FILE")
    if [ -n "$_CURRENT_KEY" ]; then
        _CURRENT_MODEL=$(_read_env_var "NIMA_LLM_MODEL" "$ENV_FILE")
        _CURRENT_BASE=$(_read_env_var "NIMA_LLM_BASE_URL" "$ENV_FILE")
        echo "   ✅ LLM already configured"
        echo "      Key:      [configured] (${#_CURRENT_KEY} chars)"
        [ -n "$_CURRENT_MODEL" ] && echo "      Model:    $_CURRENT_MODEL"
        [ -n "$_CURRENT_BASE"  ] && echo "      Base URL: $_CURRENT_BASE"
    else
        printf "   Provider [openai]: "
        read -r _LLM_PROVIDER
        _LLM_PROVIDER="${_LLM_PROVIDER:-openai}"

        printf "   API key (leave blank to skip): "
        read -rs _LLM_KEY
        echo ""

        if [ -n "$_LLM_KEY" ]; then
            case "$_LLM_PROVIDER" in
                openai)    _DEF_MODEL="gpt-4o-mini";               _DEF_BASE="https://api.openai.com/v1" ;;
                anthropic) _DEF_MODEL="claude-haiku-4-5-20251001"; _DEF_BASE="https://api.anthropic.com" ;;
                *)         _DEF_MODEL="";                          _DEF_BASE="" ;;
            esac

            printf "   Model [%s]: " "${_DEF_MODEL:-required}"
            read -r _LLM_MODEL
            _LLM_MODEL="${_LLM_MODEL:-$_DEF_MODEL}"

            if [ "$_LLM_PROVIDER" = "custom" ] || [ -z "$_DEF_BASE" ]; then
                printf "   Base URL [https://api.openai.com/v1]: "
                read -r _LLM_BASE
                _LLM_BASE="${_LLM_BASE:-https://api.openai.com/v1}"
                _set_env_var "NIMA_LLM_BASE_URL" "$_LLM_BASE" "$ENV_FILE"
            else
                # Clear any previously persisted custom URL so provider defaults apply
                _set_env_var "NIMA_LLM_BASE_URL" "" "$ENV_FILE"
            fi

            _set_env_var "NIMA_LLM_PROVIDER" "$_LLM_PROVIDER" "$ENV_FILE"
            _set_env_var "NIMA_LLM_API_KEY"  "$_LLM_KEY"      "$ENV_FILE"
            [ -n "$_LLM_MODEL" ] && _set_env_var "NIMA_LLM_MODEL" "$_LLM_MODEL" "$ENV_FILE"
            echo "   ✅ LLM configured: $_LLM_PROVIDER${_LLM_MODEL:+ / $_LLM_MODEL}"
        else
            echo "   ⚠️  Skipped — LLM features (precognition, enrichment) will not work"
            echo "      Set NIMA_LLM_API_KEY in $ENV_FILE to enable later."
        fi
    fi
    echo ""

    # ── Distill model (optional — smaller/cheaper model for summarization) ───
    echo "── Distill Model (summarization) ────────────────────────────────────────────"
    echo "   NIMA_DISTILL_MODEL is used for memory distillation and summarization"
    echo "   (Anthropic provider only). Using a smaller, cheaper model here keeps"
    echo "   costs low. Falls back to NIMA_LLM_MODEL if not set."
    echo ""
    _CURRENT=$(_read_env_var "NIMA_DISTILL_MODEL" "$ENV_FILE")
    if [ -n "$_CURRENT" ]; then
        echo "   ✅ NIMA_DISTILL_MODEL already set: $_CURRENT"
    else
        printf "   Distill model (Enter to use same as LLM model): "
        read -r _DISTILL_MODEL
        if [ -n "$_DISTILL_MODEL" ]; then
            _set_env_var "NIMA_DISTILL_MODEL" "$_DISTILL_MODEL" "$ENV_FILE"
            echo "   ✅ NIMA_DISTILL_MODEL=$_DISTILL_MODEL"
        else
            echo "   ⏭️  Skipped — will use NIMA_LLM_MODEL for distillation"
        fi
    fi
    echo ""

    # ─────────────────────────────────────────────────────────────────────────
    # 3. Embeddings
    # ─────────────────────────────────────────────────────────────────────────
    echo "── Embeddings ───────────────────────────────────────────────────────────────"
    echo "   Embeddings power semantic search and memory retrieval."
    echo "   Options:"
    echo "     local   — CPU-only sentence-transformers (no API key, slower)"
    echo "     voyage  — Voyage AI (best quality, requires VOYAGE_API_KEY)"
    echo "     openai  — OpenAI text-embedding-3-small (requires OPENAI_API_KEY)"
    echo "     ollama  — Local Ollama model (requires Ollama running)"
    echo ""
    _CURRENT=$(_read_env_var "NIMA_EMBEDDER" "$ENV_FILE")
    if [ -n "$_CURRENT" ]; then
        echo "   ✅ NIMA_EMBEDDER already set: $_CURRENT"
    else
        printf "   Embedder [local]: "
        read -r _EMBEDDER
        _EMBEDDER="${_EMBEDDER:-local}"
        _set_env_var "NIMA_EMBEDDER" "$_EMBEDDER" "$ENV_FILE"

        case "$_EMBEDDER" in
            voyage)
                _CURRENT_KEY=$(_read_env_var "VOYAGE_API_KEY" "$ENV_FILE")
                if [ -n "$_CURRENT_KEY" ]; then
                    echo "   ✅ VOYAGE_API_KEY already set (${#_CURRENT_KEY} chars)"
                else
                    printf "   Voyage API key (pa-xxx): "
                    read -rs _VK
                    echo ""
                    [ -n "$_VK" ] && _set_env_var "VOYAGE_API_KEY" "$_VK" "$ENV_FILE"
                fi
                ;;
            openai)
                _CURRENT_KEY=$(_read_env_var "OPENAI_API_KEY" "$ENV_FILE")
                if [ -n "$_CURRENT_KEY" ]; then
                    echo "   ✅ OPENAI_API_KEY already set (${#_CURRENT_KEY} chars)"
                else
                    printf "   OpenAI API key (sk-xxx): "
                    read -rs _OK
                    echo ""
                    [ -n "$_OK" ] && _set_env_var "OPENAI_API_KEY" "$_OK" "$ENV_FILE"
                fi
                ;;
            ollama)
                _CURRENT=$(_read_env_var "NIMA_OLLAMA_BASE_URL" "$ENV_FILE")
                _OL_BASE="${_CURRENT:-http://localhost:11434}"
                printf "   Ollama base URL [%s]: " "$_OL_BASE"
                read -r _OL_INPUT
                _OL_BASE="${_OL_INPUT:-$_OL_BASE}"
                _set_env_var "NIMA_OLLAMA_BASE_URL" "$_OL_BASE" "$ENV_FILE"

                _CURRENT=$(_read_env_var "NIMA_OLLAMA_MODEL" "$ENV_FILE")
                if [ -n "$_CURRENT" ]; then
                    echo "   ✅ NIMA_OLLAMA_MODEL already set: $_CURRENT"
                else
                    printf "   Ollama embedding model [nomic-embed-text]: "
                    read -r _OL_MODEL
                    _OL_MODEL="${_OL_MODEL:-nomic-embed-text}"
                    _set_env_var "NIMA_OLLAMA_MODEL" "$_OL_MODEL" "$ENV_FILE"
                fi
                ;;
        esac
        echo "   ✅ Embedder: $_EMBEDDER"
    fi
    echo ""

    # ─────────────────────────────────────────────────────────────────────────
    # 4. Feature flags
    # ─────────────────────────────────────────────────────────────────────────
    echo "── Feature Flags ────────────────────────────────────────────────────────────"
    echo "   All features are enabled by default. Press Enter to accept [Y] or type n."
    echo ""

    _prompt_feature() {
        local _VAR="$1"
        local _LABEL="$2"
        local _DESC="$3"
        local _ON_VAL="$4"
        local _OFF_VAL="$5"

        _CURRENT=$(_read_env_var "$_VAR" "$ENV_FILE")
        if [ -n "$_CURRENT" ]; then
            echo "   ✅ $_VAR already set: $_CURRENT"
            return
        fi
        echo "   $_LABEL"
        printf "      %b\n" "$_DESC"
        printf "   Enable? [Y/n]: "
        read -r _ANS
        if [ "$_ANS" = "n" ] || [ "$_ANS" = "N" ]; then
            _set_env_var "$_VAR" "$_OFF_VAL" "$ENV_FILE"
            echo "   ⏭️  $_VAR=$_OFF_VAL (disabled)"
        else
            _set_env_var "$_VAR" "$_ON_VAL" "$ENV_FILE"
            echo "   ✅ $_VAR=$_ON_VAL"
        fi
        echo ""
    }

    _prompt_feature "NER_ENABLED" \
        "NER — Named Entity Recognition" \
        "Extracts people, places, events, and topics from memories and builds a\n      knowledge graph. Powers entity-aware semantic retrieval." \
        "1" "0"

    _prompt_feature "NIMA_NER_BACKFILL_ENABLED" \
        "NER Backfill" \
        "Background worker that runs NER extraction on historical memories that\n      were stored before NER was enabled." \
        "1" "0"

    _prompt_feature "SOMNI_ENABLED" \
        "SOMNI — Dream Consolidation Engine" \
        "Runs during idle time to cluster related memories, reinforce uncertain\n      knowledge, and consolidate episodic into semantic memory." \
        "1" "0"

    # Format: "true"/"false" (not "1"/"0") — matches config.py string comparison:
    # AFFECT_MODULATION_ENABLED: .strip().lower() in {"1", "true", "yes", "on"}
    _prompt_feature "AFFECT_MODULATION_ENABLED" \
        "Affect Modulation" \
        "Detects emotional tone in real-time and modulates response style based\n      on the Panksepp 7-affect system (SEEKING, CARE, FEAR, etc.)." \
        "true" "false"

    _prompt_feature "NIMA_ENRICHMENT_WORKER_ENABLED" \
        "Enrichment Worker" \
        "Background worker that enriches new memories with summaries, entity\n      tags, importance scores, and type classification via the LLM." \
        "1" "0"

    _prompt_feature "NIMA_EMBEDDING_CACHE" \
        "Embedding Cache" \
        "In-memory cache for embedding vectors. Speeds up repeated semantic\n      lookups significantly. Recommended unless memory is very limited." \
        "1" "0"

    # ─────────────────────────────────────────────────────────────────────────
    # 5. Affect tagging (Ollama LLM-based, opt-in)
    # ─────────────────────────────────────────────────────────────────────────
    echo "── Affect Tagging (optional, Ollama) ────────────────────────────────────────"
    echo "   Uses a local Ollama LLM to classify the emotional affect of each memory."
    echo "   Requires Ollama running locally. Distinct from AFFECT_MODULATION_ENABLED"
    echo "   (which uses rule-based VADER; this is the deeper LLM-based classifier)."
    echo ""
    _CURRENT=$(_read_env_var "NIMA_AFFECT_MODEL" "$ENV_FILE")
    if [ -n "$_CURRENT" ]; then
        echo "   ✅ NIMA_AFFECT_MODEL already set: $_CURRENT"
    else
        printf "   Enable LLM-based affect tagging? [y/N]: "
        read -r _AFFECT_ENABLE
        if [ "$_AFFECT_ENABLE" = "y" ] || [ "$_AFFECT_ENABLE" = "Y" ]; then
            printf "   Ollama model (e.g. llama3.2): "
            read -r _AFFECT_MODEL
            if [ -n "$_AFFECT_MODEL" ]; then
                _set_env_var "NIMA_AFFECT_MODEL" "$_AFFECT_MODEL" "$ENV_FILE"
                echo "   ✅ NIMA_AFFECT_MODEL=$_AFFECT_MODEL"
            else
                echo "   ⚠️  No model specified — NIMA_AFFECT_MODEL not set"
            fi

            _CURRENT=$(_read_env_var "NIMA_OLLAMA_BASE_URL" "$ENV_FILE")
            if [ -z "$_CURRENT" ]; then
                printf "   Ollama base URL [http://localhost:11434]: "
                read -r _OL_BASE
                _OL_BASE="${_OL_BASE:-http://localhost:11434}"
                _set_env_var "NIMA_OLLAMA_BASE_URL" "$_OL_BASE" "$ENV_FILE"
            fi
        else
            echo "   ⏭️  Skipped — set NIMA_AFFECT_MODEL in $ENV_FILE to enable later"
        fi
    fi
    echo ""

    # ─────────────────────────────────────────────────────────────────────────
    # 6. Security keys (auto-generated)
    # ─────────────────────────────────────────────────────────────────────────
    echo "── Security ─────────────────────────────────────────────────────────────────"
    _CURRENT=$(_read_env_var "OPENCLAW_SESSION_KEY" "$ENV_FILE")
    if [ -n "$_CURRENT" ] && [ "$_CURRENT" != "cron" ] && [ "$_CURRENT" != "change_me_random_secret" ]; then
        echo "   ✅ OPENCLAW_SESSION_KEY already set (${#_CURRENT} chars)"
    else
        _SK=$(openssl rand -hex 32 2>/dev/null || python3 -c "import secrets; print(secrets.token_hex(32))")
        _set_env_var "OPENCLAW_SESSION_KEY" "$_SK" "$ENV_FILE"
        echo "   ✅ OPENCLAW_SESSION_KEY generated (${#_SK} chars)"
    fi

    _CURRENT=$(_read_env_var "NIMA_HMAC_KEY" "$ENV_FILE")
    if [ -n "$_CURRENT" ] && [ "$_CURRENT" != "nima-core-default-hmac-key-CHANGE-ME-IN-PRODUCTION" ]; then
        echo "   ✅ NIMA_HMAC_KEY already set (${#_CURRENT} chars)"
    else
        _HK=$(openssl rand -hex 32 2>/dev/null || python3 -c "import secrets; print(secrets.token_hex(32))")
        _set_env_var "NIMA_HMAC_KEY" "$_HK" "$ENV_FILE"
        echo "   ✅ NIMA_HMAC_KEY generated (${#_HK} chars)"
    fi
    echo ""

    echo "   ✅ Environment written to $ENV_FILE"
    echo ""

    # ─────────────────────────────────────────────────────────────────────────
    # 7. Cron jobs
    # ─────────────────────────────────────────────────────────────────────────
    echo "── Cron Jobs ────────────────────────────────────────────────────────────────"
    echo "   NIMA's cognitive lifecycle runs through 8 scheduled OpenClaw cron jobs."
    echo "   Jobs are stored in ~/.openclaw/cron/jobs.json."
    echo "   For each job below: press Enter to accept the default schedule, type a"
    echo "   custom cron expression to change it, or type 'n' to skip it."
    echo ""
    echo "   Notation: 'daily 2AM' = '0 2 * * *'  |  'every 4h' = '0 */4 * * *'"
    echo "   Critical jobs are required for NIMA to function. Recommended = optional."
    echo ""

    CRON_FILE="$HOME/.openclaw/cron/jobs.json"
    _NIMA_CORE_PATH="$SCRIPT_DIR"

    # Detect already-installed jobs
    _INSTALLED_IDS=""
    if [ -f "$CRON_FILE" ]; then
        _INSTALLED_IDS=$(python3 -c "
import json
try:
    data = json.load(open('$CRON_FILE'))
    print(' '.join(j.get('id','') for j in data.get('jobs',[])))
except:
    print('')
" 2>/dev/null)
    fi

    # Shared settings (asked once, before per-job prompts)
    printf "   NIMA_CORE_PATH [$_NIMA_CORE_PATH]: "
    read -r _CP_INPUT
    _NIMA_CORE_PATH="${_CP_INPUT:-$_NIMA_CORE_PATH}"

    printf "   Timezone [America/New_York]: "
    read -r _TZ
    _TZ="${_TZ:-America/New_York}"

    # Derive the default agent id from NIMA_BOT_NAME set earlier in the
    # Identity section. A cron job whose `agentId` is literally "main"
    # spawns with a session key like `agent:main:telegram:direct:<id>`,
    # which is ambiguous across bots and caused production incidents
    # where the wrong bot picked up another bot's cron work. Using the
    # bot's own name produces `agent:<botname>:...`, which is unique
    # per deployment.
    #
    # We read NIMA_BOT_NAME from the .env file we just wrote above, so
    # this stays in sync even if the operator customizes the bot name
    # later — no hardcoded default, just whatever the install chose.
    _BOT_NAME=$(_read_env_var "NIMA_BOT_NAME" "$ENV_FILE")
    _AGENT_DEFAULT="${_BOT_NAME:-main}"
    printf "   Agent ID [$_AGENT_DEFAULT]: "
    read -r _AGENT_ID
    _AGENT_ID="${_AGENT_ID:-$_AGENT_DEFAULT}"
    # Guard: warn if the operator ends up with a bare "main" despite a
    # known bot name. Honor the choice (there may be a reason), but make
    # the session-key-collision risk visible so it is not a silent gotcha.
    if [ "$_AGENT_ID" = "main" ] && [ -n "$_BOT_NAME" ]; then
        echo "   ⚠️  Note: using 'main' as agentId — cron session keys"
        echo "      will be agent:main:... rather than agent:$_BOT_NAME:... ."
        echo "      This is OK for single-bot deployments but can collide"
        echo "      with other bots on the same gateway. Re-run install to"
        echo "      change."
    fi
    echo ""

    # _prompt_cron_job VAR_NAME "id" "label" "schedule_default" "CRITICAL|recommended" "description"
    # Writes "id=expr" into _CRON_CHOSEN if user accepts/customizes, nothing if skipped.
    _CRON_CHOSEN=""

    _prompt_cron_job() {
        local _ID="$1" _LABEL="$2" _DEFAULT="$3" _PRIORITY="$4" _DESC="$5"

        # Skip if already installed
        if echo "$_INSTALLED_IDS" | grep -qw "$_ID"; then
            echo "   ✅ $_LABEL — already configured, skipping"
            echo ""
            return
        fi

        echo "   [$_PRIORITY] $_LABEL"
        printf "      %b\n" "$_DESC"
        printf "   Install? [Enter=yes, n=skip, or enter custom cron expr] (default: $_DEFAULT): "
        read -r _ANS

        if [ "$_ANS" = "n" ] || [ "$_ANS" = "N" ]; then
            echo "   ⏭️  Skipped"
        elif [ -z "$_ANS" ]; then
            _CRON_CHOSEN="$_CRON_CHOSEN|$_ID::$_DEFAULT"
            echo "   ✅ $_LABEL — schedule: $_DEFAULT"
        else
            # User typed a custom expression
            _CRON_CHOSEN="$_CRON_CHOSEN|$_ID::$_ANS"
            echo "   ✅ $_LABEL — schedule: $_ANS (custom)"
        fi
        echo ""
    }

    _prompt_cron_job \
        "nima-dream-consolidation" \
        "Dream Consolidation" \
        "0 2 * * *" \
        "CRITICAL" \
        "Clusters related memories into insights and patterns during idle time.\n      Runs SOMNI consolidation engine — the cognitive backbone of long-term memory."

    _prompt_cron_job \
        "nima-memory-pruner" \
        "Memory Pruner" \
        "0 2 * * *" \
        "CRITICAL" \
        "Removes low-importance, stale, and ghost memories to keep the DB lean.\n      Uses the Darwin cosine-similarity algorithm to detect near-duplicates."

    _prompt_cron_job \
        "nima-embedding-index" \
        "Embedding Index Rebuild" \
        "0 3 * * *" \
        "CRITICAL" \
        "Rebuilds the FAISS semantic search index from stored embeddings.\n      Without this, semantic retrieval falls back to slow brute-force search."

    _prompt_cron_job \
        "nima-precognition-miner" \
        "Precognition Miner" \
        "0 6 * * *" \
        "CRITICAL" \
        "Mines memory patterns to generate precognitions — anticipatory context\n      injected at session start so NIMA knows what's likely relevant today."

    _prompt_cron_job \
        "nima-precognitive-actions" \
        "Precognitive Actions" \
        "0 */4 * * *" \
        "CRITICAL" \
        "Pre-warms the context cache every 4 hours using the current precognition\n      tier. Determines recommended model, mood, and readiness level per session."

    _prompt_cron_job \
        "nima-delta-scorer" \
        "Delta Scorer" \
        "30 3 * * *" \
        "recommended" \
        "Scores memory importance using temporal decay and novelty signals.\n      Marks low-scoring memories as ghosts for eventual pruning."

    _prompt_cron_job \
        "nima-deduplication" \
        "Deduplication" \
        "0 4 * * 0" \
        "recommended" \
        "Weekly pass that finds semantically near-duplicate memories and collapses\n      them using Darwinian selection (keeps the highest-quality version)."

    _prompt_cron_job \
        "lucid-memory-moments" \
        "Lucid Memory Moments" \
        "0 10,14,18,20 * * *" \
        "recommended" \
        "Surfaces a relevant memory 4x/day during active hours as a spontaneous\n      lucid moment — keeps long-term context alive between sessions."

    # Install chosen jobs
    _CHOSEN_COUNT=$(echo "$_CRON_CHOSEN" | tr '|' '\n' | grep -c '::' 2>/dev/null || echo 0)
    if [ "$_CHOSEN_COUNT" -eq 0 ]; then
        echo "   ⏭️  No cron jobs installed — add them later via ./install.sh or see INSTALL.md"
    else
        mkdir -p "$(dirname "$CRON_FILE")"
        python3 - "$CRON_FILE" "$_NIMA_CORE_PATH" "$_TZ" "$_AGENT_ID" "$_CRON_CHOSEN" <<'PYEOF'
import json, sys, os

cron_file  = sys.argv[1]
nima_path  = sys.argv[2]
tz         = sys.argv[3]
agent_id   = sys.argv[4]
chosen_raw = sys.argv[5].strip()   # "id1::expr1|id2::expr2|..."

# Parse chosen jobs: {"id": "expr", ...}
# Format: "id1::expr1|id2::expr2|..." (| separates jobs, :: separates id from expr)
chosen = {}
for token in chosen_raw.split('|'):
    token = token.strip()
    if '::' in token:
        jid, expr = token.split('::', 1)
        chosen[jid.strip()] = expr.strip()

p = nima_path

MSGS = {
  "nima-dream-consolidation": (
    f"Run NIMA dream consolidation. Execute: NIMA_LLM_MODEL=$NIMA_LLM_MODEL NIMA_LLM_API_KEY=$NIMA_LLM_API_KEY NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL {p}/.venv/bin/python3 -c "
    f"\"import sys; sys.path.insert(0,'{p}'); from nima_core.dream_consolidation import consolidate; "
    f"r=consolidate(hours=24); print(f'Dreams: {{r.get(\\\"memories_in\\\",0)}} memories, "
    f"{{r.get(\\\"patterns\\\",0)}} patterns, {{r.get(\\\"insights\\\",0)}} insights')\". Report the results.",
    600, None
  ),
  "nima-memory-pruner": (
    f"Run NIMA memory pruning. Execute: NIMA_LLM_MODEL=$NIMA_LLM_MODEL NIMA_LLM_API_KEY=$NIMA_LLM_API_KEY NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL NIMA_CAPTURE_CLI={p}/scripts/capture.py "
    f"{p}/.venv/bin/python3 -m nima_core.memory_pruner --min-age 1 --live. Report the results.",
    600, None
  ),
  "nima-embedding-index": (
    f"Run NIMA embedding backfill. Execute: NIMA_LLM_MODEL=$NIMA_LLM_MODEL NIMA_LLM_API_KEY=$NIMA_LLM_API_KEY NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL {p}/.venv/bin/python3 "
    f"{p}/scripts/backfill_embeddings.py --batch-size 64. "
    f"If output contains 'no_signal' or '0 remaining', output NOTHING and stop. Otherwise report progress.",
    300, None
  ),
  "nima-precognition-miner": (
    f"Run NIMA precognition mining. Execute: NIMA_LLM_MODEL=$NIMA_LLM_MODEL NIMA_LLM_API_KEY=$NIMA_LLM_API_KEY NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL {p}/.venv/bin/python3 -m nima_core.precognition scan. "
    f"If output contains \"status\": \"no_signal\", output NOTHING and stop. Otherwise report patterns generated.",
    120, None
  ),
  "nima-precognitive-actions": (
    f"Run NIMA precognitive briefing. Execute: NIMA_LLM_MODEL=$NIMA_LLM_MODEL NIMA_LLM_API_KEY=$NIMA_LLM_API_KEY NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL {p}/.venv/bin/python3 "
    f"-c \"from nima_core.precognition import NimaPrecognition; print(NimaPrecognition().inject('') or 'NO_SIGNAL')\". "
    f"If output is 'NO_SIGNAL' or empty, output NOTHING and stop. "
    f"Otherwise report the briefing — the surfaced follow-up items (unfinished work, blockers, open threads).",
    120, 300000
  ),
  "nima-delta-scorer": (
    f"Run NIMA delta scoring. Execute: NIMA_LLM_MODEL=$NIMA_LLM_MODEL NIMA_LLM_API_KEY=$NIMA_LLM_API_KEY NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL {p}/.venv/bin/python3 -m nima_core.delta_scorer score. "
    f"If output contains 'no_signal', output NOTHING and stop. Otherwise report nodes scored, decayed, and ghosted.",
    120, None
  ),
  "nima-deduplication": (
    f"Run NIMA Darwinian deduplication. Execute: NIMA_LLM_MODEL=$NIMA_LLM_MODEL NIMA_LLM_API_KEY=$NIMA_LLM_API_KEY NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL {p}/.venv/bin/python3 -m nima_core.darwinism --seeds 50. "
    f"If output contains 'no_signal' or '0 clusters', output NOTHING and stop. "
    f"Otherwise report clusters found and memories ghosted.",
    300, None
  ),
  "lucid-memory-moments": (
    f"Run NIMA lucid memory moments. Execute: set -a; . ~/.nima/.env; set +a; cd \"{p}\" && NIMA_HOME=\"$HOME/.nima\" OPENCLAW_SESSION_KEY=\"${{NIMA_BOT_NAME}}-telegram\" {p}/.venv/bin/python3 -m nima_core.lucid_moments --force. "
    f"If output contains 'no_signal' or is empty, output NOTHING and stop. If a lucid moment was surfaced, output only the lucid memory text. If the command fails, do not send the raw command error to Telegram; instead report a short actionable failure summary only.",
    300, None
  ),
}

# Load or init cron file
if os.path.exists(cron_file):
    try:
        data = json.loads(open(cron_file).read())
    except Exception:
        data = {"jobs": []}
else:
    data = {"jobs": []}

if "jobs" not in data:
    data["jobs"] = []

existing_ids = {j.get("id", "") for j in data["jobs"]}
added = []

for job_id, expr in chosen.items():
    if job_id in existing_ids or job_id not in MSGS:
        continue
    msg, timeout, stagger = MSGS[job_id]
    sched = {"kind": "cron", "expr": expr, "tz": tz}
    if stagger:
        sched["staggerMs"] = stagger
    entry = {
        "id": job_id,
        "agentId": agent_id,
        "name": job_id,
        "enabled": True,
        "schedule": sched,
        "sessionTarget": "isolated",
        "wakeMode": "now",
        "payload": {
            "kind": "agentTurn",
            "message": msg,
            "timeoutSeconds": timeout,
        },
    }
    data["jobs"].append(entry)
    added.append(job_id)

with open(cron_file, "w") as f:
    json.dump(data, f, indent=2)

for j in added:
    print(f"   ✅ {j}")
if not added:
    print("   ℹ️  No new jobs added (all already present or none selected)")
PYEOF
        echo "   ✅ Cron jobs written to $CRON_FILE"
        echo "   ℹ️  Restart OpenClaw to activate: openclaw gateway restart"
    fi
    echo ""

    # ─────────────────────────────────────────────────────────────────────────
    # 8. Federation
    # ─────────────────────────────────────────────────────────────────────────
    echo "── Federation (optional) ────────────────────────────────────────────────────"
    echo "   Share memories between multiple NIMA instances. Three options:"
    echo ""
    echo "     disabled — standalone, nothing to configure  (default)"
    echo "     leaf     — push memories to a central hub"
    echo "     hub      — accept memory pushes from leaf nodes"
    echo ""

    _CURRENT_ROLE=$(_read_env_var "NIMA_FEDERATION_ROLE" "$ENV_FILE")
    if [ -n "$_CURRENT_ROLE" ] && [ "$_CURRENT_ROLE" != "disabled" ]; then
        echo "   ✅ NIMA_FEDERATION_ROLE already set: $_CURRENT_ROLE"
    else
        printf "   Role [disabled/leaf/hub] (Enter = disabled): "
        read -r _FED_ROLE
        _FED_ROLE="${_FED_ROLE:-disabled}"

        case "$_FED_ROLE" in
            leaf)
                # ── Leaf: two steps — set env vars now, provision later ────────
                echo ""
                echo "   🔗 Leaf setup — 2 steps:"
                echo "      Step 1 (now):  set hub URL and node ID"
                echo "      Step 2 (next): run provisioning to exchange the admission"
                echo "                     token your hub admin gives you for a JWT"
                echo ""

                printf "   Hub URL (e.g. https://hub.example.ts.net): "
                read -r _FED_HUB_URL
                if [ -z "$_FED_HUB_URL" ]; then
                    echo "   ⚠️  Hub URL required — skipping. Add to ~/.nima/.env later:"
                    echo "      NIMA_FEDERATION_ROLE=leaf"
                    echo "      NIMA_FEDERATION_HUB_URL=https://your-hub"
                    echo "      NIMA_FEDERATION_NODE_ID=leaf-yourname"
                else
                    _DEF_NODE="leaf-$(hostname -s 2>/dev/null || echo node)"
                    printf "   Node ID [$_DEF_NODE]: "
                    read -r _FED_NODE_ID
                    _FED_NODE_ID="${_FED_NODE_ID:-$_DEF_NODE}"

                    _set_env_var "NIMA_FEDERATION_ROLE"    "leaf"          "$ENV_FILE"
                    _set_env_var "NIMA_FEDERATION_HUB_URL" "$_FED_HUB_URL" "$ENV_FILE"
                    _set_env_var "NIMA_FEDERATION_NODE_ID" "$_FED_NODE_ID" "$ENV_FILE"
                    echo "   ✅ env vars written"
                    echo ""
                    echo "   Step 2 — get an admission token from your hub admin:"
                    echo "     (hub runs): python3 scripts/federation_mint_admission_token.py \\"
                    echo "                   --node-id $_FED_NODE_ID --ttl 3600"
                    echo "   Then provision this leaf (paste token when prompted):"
                    echo "     python3 scripts/federation_provision_leaf.py \\"
                    echo "       --hub-url $_FED_HUB_URL \\"
                    echo "       --node-id $_FED_NODE_ID \\"
                    echo "       --admission-token-file -"
                    echo ""
                    printf "   Run provisioning now (token ready)? [y/N]: "
                    read -r _RUN_PROV
                    if [ "$_RUN_PROV" = "y" ] || [ "$_RUN_PROV" = "Y" ]; then
                        _PROV="$SCRIPT_DIR/scripts/federation_provision_leaf.py"
                        if [ -f "$_PROV" ]; then
                            python3 "$_PROV" \
                                --hub-url "$_FED_HUB_URL" \
                                --node-id "$_FED_NODE_ID" \
                                --admission-token-file -
                            _KEY="$HOME/.nima/federation/hub.key"
                            [ -f "$_KEY" ] && _set_env_var "NIMA_FEDERATION_KEY_PATH" "$_KEY" "$ENV_FILE"
                        else
                            echo "   ⚠️  Script not found — run manually from the nima-core directory"
                        fi
                    else
                        echo "   ⏭️  Run the provisioning command above when you have the token"
                    fi
                fi
                ;;

            hub)
                # ── Hub: generate key, set role — done ────────────────────────
                echo ""
                echo "   🏠 Hub setup"
                echo ""

                _FED_ADMIN=$(_read_env_var "NIMA_FEDERATION_ADMIN_NODE_ID" "$ENV_FILE")
                printf "   Admin node ID [${_FED_ADMIN:-nima-hub-admin}]: "
                read -r _ADMIN_INPUT
                _FED_ADMIN="${_ADMIN_INPUT:-${_FED_ADMIN:-nima-hub-admin}}"

                _HUB_KEY="$HOME/.nima/federation/hub.key"
                mkdir -p "$(dirname "$_HUB_KEY")"
                if [ -f "$_HUB_KEY" ]; then
                    echo "   ✅ Signing key already exists: $_HUB_KEY"
                else
                    python3 -c "
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption
import os, sys
key = Ed25519PrivateKey.generate()
raw = key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
path = os.path.expanduser(sys.argv[1])
os.makedirs(os.path.dirname(path), exist_ok=True)
open(path, 'wb').write(raw)
os.chmod(path, 0o600)
" "$_HUB_KEY" 2>/dev/null \
                    || { openssl rand -out "$_HUB_KEY" 32 2>/dev/null && chmod 600 "$_HUB_KEY"; }
                    echo "   ✅ Signing key generated: $_HUB_KEY"
                fi

                _set_env_var "NIMA_FEDERATION_ROLE"          "hub"         "$ENV_FILE"
                _set_env_var "NIMA_FEDERATION_ADMIN_NODE_ID" "$_FED_ADMIN" "$ENV_FILE"
                _set_env_var "NIMA_FEDERATION_KEY_PATH"      "$_HUB_KEY"   "$ENV_FILE"
                echo "   ✅ NIMA_FEDERATION_ROLE=hub  (admin: $_FED_ADMIN)"
                echo ""
                echo "   To add a leaf, run:"
                echo "     python3 scripts/federation_mint_admission_token.py --node-id <leaf-id> --ttl 3600"
                echo "   Share the printed token securely with the leaf operator."
                ;;

            disabled|"")
                _set_env_var "NIMA_FEDERATION_ROLE" "disabled" "$ENV_FILE"
                echo "   ✅ Federation disabled (standalone)"
                ;;

            *)
                echo "   ⚠️  Unknown role '$_FED_ROLE' — skipping. Set NIMA_FEDERATION_ROLE manually."
                ;;
        esac
    fi
    echo ""

    # ── Section 9: API Service + Claude Code Hooks ────────────────────────────
    echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    echo "⚙️  Section 9 of 9: API Service & Claude Code Hooks"
    echo ""
    printf "%b\n" "   The NIMA API server (port 8766) must be running for memories to work.\n   Without a persistent service, if it crashes or the machine restarts,\n   memory writes fail silently until you manually restart it."
    echo ""

    # ── 9a: Persistent API service ────────────────────────────────────────────
    _NIMA_CORE_DIR="$(pwd)"
    _PYTHON3_PATH="$(command -v python3)"
    _NIMA_LOG_DIR="$NIMA_HOME/logs"
    mkdir -p "$_NIMA_LOG_DIR"

    _OS="$(uname -s)"
    if [ "$_OS" = "Darwin" ]; then
        _PLIST_DEST="$HOME/Library/LaunchAgents/com.nima.api.plist"
        _PLIST_SRC="$_NIMA_CORE_DIR/scripts/com.nima.api.plist"
        _SVC_INSTALLED=false
        if [ -f "$_PLIST_DEST" ]; then
            echo "   ✅ launchd service already installed: $_PLIST_DEST"
            _SVC_INSTALLED=true
        fi
        if [ "$_SVC_INSTALLED" = false ]; then
            printf "%b\n" "   Runs at login, auto-restarts on crash. Logs → $_NIMA_LOG_DIR/nima-api.log\n   Without this, you must start the server manually each session."
            printf "   Install NIMA API as a persistent macOS launchd service? [Y/n]: "
            read -r _INSTALL_SVC
            _INSTALL_SVC="${_INSTALL_SVC:-Y}"
            if [[ "$_INSTALL_SVC" =~ ^[Yy]$ ]]; then
                mkdir -p "$HOME/Library/LaunchAgents"
                # Escape & and \ in PATH to avoid sed replacement misinterpretation
                _SAFE_PATH=$(printf '%s' "$PATH" | sed 's/[&\]/\\&/g')
                sed \
                    -e "s|__PYTHON3__|$_PYTHON3_PATH|g" \
                    -e "s|__NIMA_CORE_DIR__|$_NIMA_CORE_DIR|g" \
                    -e "s|__HOME__|$HOME|g" \
                    -e "s|__PATH__|$_SAFE_PATH|g" \
                    -e "s|__NIMA_HOME__|$NIMA_HOME|g" \
                    "$_PLIST_SRC" > "$_PLIST_DEST"
                launchctl unload "$_PLIST_DEST" 2>/dev/null || true
                launchctl load   "$_PLIST_DEST" 2>/dev/null && \
                    echo "   ✅ launchd service installed and started" || \
                    echo "   ⚠️  Installed plist but launchctl load failed — try: launchctl load $_PLIST_DEST"
            else
                echo "   ℹ️  Skipped. To start manually: python3 -m nima_core.api.server"
                echo "   To install later: copy scripts/com.nima.api.plist → ~/Library/LaunchAgents/ and launchctl load"
            fi
        fi
    elif [ "$_OS" = "Linux" ]; then
        _SVC_DEST="$HOME/.config/systemd/user/nima-api.service"
        _SVC_SRC="$_NIMA_CORE_DIR/scripts/nima-api.service"
        _SVC_INSTALLED=false
        if [ -f "$_SVC_DEST" ]; then
            echo "   ✅ systemd user service already installed: $_SVC_DEST"
            _SVC_INSTALLED=true
        fi
        if [ "$_SVC_INSTALLED" = false ]; then
            printf "%b\n" "   Runs at login, auto-restarts on crash. Logs via journalctl --user -u nima-api\n   Without this, you must start the server manually each session."
            printf "   Install NIMA API as a persistent Linux systemd user service? [Y/n]: "
            read -r _INSTALL_SVC
            _INSTALL_SVC="${_INSTALL_SVC:-Y}"
            if [[ "$_INSTALL_SVC" =~ ^[Yy]$ ]]; then
                mkdir -p "$HOME/.config/systemd/user"
                # Escape & and \ in PATH to avoid sed replacement misinterpretation
                _SAFE_PATH=$(printf '%s' "$PATH" | sed 's/[&\]/\\&/g')
                sed \
                    -e "s|__PYTHON3__|$_PYTHON3_PATH|g" \
                    -e "s|__NIMA_CORE_DIR__|$_NIMA_CORE_DIR|g" \
                    -e "s|__HOME__|$HOME|g" \
                    -e "s|__PATH__|$_SAFE_PATH|g" \
                    "$_SVC_SRC" > "$_SVC_DEST"
                systemctl --user daemon-reload 2>/dev/null || true
                systemctl --user enable --now nima-api 2>/dev/null && \
                    echo "   ✅ systemd service installed and started" || \
                    echo "   ⚠️  Installed unit but systemctl failed — try: systemctl --user enable --now nima-api"
            else
                echo "   ℹ️  Skipped. To start manually: python3 -m nima_core.api.server"
                echo "   To install later: see scripts/nima-api.service"
            fi
        fi
    else
        echo "   ℹ️  Non-macOS/Linux detected — start the API server manually:"
        echo "     python3 -m nima_core.api.server"
    fi
    echo ""

    # ── 9b: Claude Code hooks ─────────────────────────────────────────────────
    # Note: nima-claude-code-hooks/ provides a newer per-project hook implementation
    # (UserPromptSubmit prefetch + Stop memorize + SessionStart health).
    # See docs/GATEWAY_SETUP.md §8 for per-project .claude/settings.json setup.
    _HOOK_SCRIPT="$_NIMA_CORE_DIR/scripts/nima_claude_hook.py"
    _CC_SETTINGS="$HOME/.claude/settings.json"
    if [ -f "$_CC_SETTINGS" ] && grep -q "nima_claude_hook" "$_CC_SETTINGS" 2>/dev/null; then
        echo "   ✅ Claude Code hooks already installed"
    else
        printf "%b\n" "   Adds UserPromptSubmit hook (retrieves memories before each message)\n   and Stop hook (persists conversation after each response).\n   Requires Claude Code CLI. Edits $HOME/.claude/settings.json.\n   Skip if you use only OpenClaw or another agent."
        printf "   Install NIMA hooks for Claude Code? [Y/n]: "
        read -r _INSTALL_CC_HOOKS
        _INSTALL_CC_HOOKS="${_INSTALL_CC_HOOKS:-Y}"
        if [[ "$_INSTALL_CC_HOOKS" =~ ^[Yy]$ ]]; then
            # Ensure ~/.claude exists
            mkdir -p "$HOME/.claude"
            if [ ! -f "$_CC_SETTINGS" ]; then
                echo '{}' > "$_CC_SETTINGS"
            fi
            # Inject hooks via Python (safe JSON merge, doesn't clobber existing hooks)
            python3 - "$_CC_SETTINGS" "$_HOOK_SCRIPT" <<'PYEOF'
import json, sys
from pathlib import Path

settings_path = sys.argv[1]
hook_script   = sys.argv[2]

with open(settings_path) as f:
    settings = json.load(f)

hooks = settings.setdefault("hooks", {})

retrieve_cmd = f"python3 {hook_script} retrieve"
memorize_cmd = f"python3 {hook_script} memorize"

def _has_hook(hook_list, cmd):
    for entry in hook_list:
        for h in entry.get("hooks", []):
            if h.get("command") == cmd:
                return True
    return False

ups = hooks.setdefault("UserPromptSubmit", [])
if not _has_hook(ups, retrieve_cmd):
    ups.append({"hooks": [{"type": "command", "command": retrieve_cmd}]})

stop = hooks.setdefault("Stop", [])
if not _has_hook(stop, memorize_cmd):
    stop.append({"hooks": [{"type": "command", "command": memorize_cmd}]})

with open(settings_path, "w") as f:
    json.dump(settings, f, indent=2)
print(f"   ✅ NIMA hooks written to {settings_path}")
PYEOF
            chmod +x "$_HOOK_SCRIPT"
        else
            echo "   ℹ️  Skipped. To add later, add to ~/.claude/settings.json:"
            echo "     \"hooks\": {"
            echo "       \"UserPromptSubmit\": [{\"hooks\": [{\"type\": \"command\", \"command\": \"python3 $_HOOK_SCRIPT retrieve\"}]}],"
            echo "       \"Stop\": [{\"hooks\": [{\"type\": \"command\", \"command\": \"python3 $_HOOK_SCRIPT memorize\"}]}]"
            echo "     }"
        fi
    fi
    echo ""
fi

# ── Database initialization ───────────────────────────────────────────────────
echo ""
echo "🗄️  Initializing database schema..."
NIMA_HOME="${NIMA_HOME:-$HOME/.nima}"
if [ -d "$SCRIPT_DIR/scripts" ] && [ -f "$SCRIPT_DIR/scripts/init_db.py" ]; then
    NIMA_HOME="$NIMA_HOME" python3 "$SCRIPT_DIR/scripts/init_db.py" --verbose 2>&1 | sed 's/^/   /' || \
        echo "   ⚠️  init_db.py had errors — run manually: python3 scripts/init_db.py --verbose"
else
    echo "   ⚠️  scripts/init_db.py not found — database will initialize on first API server start"
fi

# Quick schema sanity check after init
_NIMA_DB="$NIMA_HOME/memory/nima.db"
if [ -f "$_NIMA_DB" ]; then
    python3 - "$_NIMA_DB" <<'SCHEMAPY' 2>/dev/null
import sqlite3, sys

db = sys.argv[1]
c = sqlite3.connect(db, timeout=5.0)
existing = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
EXPECTED = [
    "memory_nodes", "memory_edges", "memory_turns", "memory_entities",
    "memory_kernels", "memory_affective_tags", "entities", "edges",
    "entity_versions", "knowledge_relations", "entity_processing_log",
    "entity_affective_profiles", "bayes_scores", "hebbian_edges",
    "embedding_cache", "dream_vectors", "tool_call_memories",
    "nima_dream_runs", "nima_insights", "nima_patterns",
    "nima_suppressed_memories", "nima_pruner_runs", "nima_lucid_moments",
    "dream_memories", "somni_consolidation_runs",
    "user_groups", "admission_keys", "admission_tokens",
    "federation_pull_cursor", "profiles", "response_patterns",
]
missing = [t for t in EXPECTED if t not in existing]
if missing:
    print(f"   ⚠️  {len(missing)} tables still missing after init: {', '.join(missing)}")
    print(f"      FIX: NIMA_HOME=$NIMA_HOME python3 scripts/init_db.py --verbose")
else:
    print(f"   ✅ Schema complete: all {len(EXPECTED)} tables created")
c.close()
SCHEMAPY
else
    echo "   ℹ️  nima.db not yet created — will initialize on first API server start"
fi
echo ""

# Verify installation
echo ""
echo "🔍 Verifying installation..."

# Check essential files
REQUIRED_FILES=(
    "nima_core/__init__.py"
    "nima_core/cognition/rrf_retriever.py"
    "nima_core/storage/unified_db.py"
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
python3 -m py_compile nima_core/cognition/rrf_retriever.py || exit 1
python3 -m py_compile nima_core/storage/unified_db.py || exit 1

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

# ── Hermes memory plugin (optional, if Hermes is installed) ──────────────────
if [ -d "$HOME/.hermes/plugins" ] || [ -d "$HOME/.hermes" ]; then
    echo "🔌 Installing Hermes memory plugin..."
    mkdir -p "$HOME/.hermes/plugins"
    HERMES_PLUGIN_DST="$HOME/.hermes/plugins/nima"
    if [ -L "$HERMES_PLUGIN_DST" ]; then
        echo "   ✅ Hermes plugin symlink already exists"
    elif [ -d "$HERMES_PLUGIN_DST" ]; then
        echo "   ✅ Hermes plugin directory already exists"
    else
        ln -s "$_NIMA_CORE_PATH/hermes-memory-plugin" "$HERMES_PLUGIN_DST"
        echo "   ✅ Hermes plugin symlinked → $HERMES_PLUGIN_DST"
    fi
    echo "   ℹ️  Add 'memory:\\n  provider: nima' to ~/.hermes/config.yaml"
fi

# Run doctor in strict mode as the install gate. Diagnostics is the single
# source of truth for "is this install healthy" — if it reports any error,
# the install is not done. We deliberately do not declare 🎉 success in that
# case; operators should fix the reported issues and re-run doctor.
echo ""
echo "🩺 Running full health check..."
if bash scripts/doctor.sh --strict; then
    DOCTOR_RC=0
else
    DOCTOR_RC=$?
fi

if [ "$DOCTOR_RC" -ne 0 ]; then
    echo ""
    echo "❌ Installation incomplete — diagnostics reported errors above."
    echo "   Fix the items marked ❌, then re-run:"
    echo "     bash scripts/doctor.sh --strict"
    echo ""
    echo "   For more detail on a single check:"
    echo "     bash scripts/doctor.sh <check.name>"
    echo "   List all check names:"
    echo "     bash scripts/doctor.sh --list"
    exit "$DOCTOR_RC"
fi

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
echo "  3. Run doctor: bash scripts/doctor.sh"
echo "  4. Restart OpenClaw: openclaw gateway restart"
echo ""
echo "Security fixes included:"
echo "  ✓ v3.3.2: Hardcoded credentials, DB leak, bare except"
echo "  ✓ v3.3.3: Path traversal, type hints, timeouts, error messages, retry logic, process guard"
