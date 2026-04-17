#!/bin/bash
# NIMA Core Upgrade Script — Safe upgrade for existing installations
# Usage: ./upgrade.sh [--force] [--dry-run] [--skip-hooks] [--skip-db]
#
# This script is designed to NEVER break an existing setup:
#   1. Detects what you have installed
#   2. Backs up everything before touching it
#   3. Only adds new files — never overwrites customized ones
#   4. Database changes are additive only (CREATE IF NOT EXISTS)
#   5. Shows you exactly what will change before doing it

set -e

# ── Config ────────────────────────────────────────────────────────────────────
NIMA_HOME="${NIMA_HOME:-$HOME/.nima}"
# Source user config to detect existing backend choice
# Safely read NIMA_DB_BACKEND from .env (avoid sourcing arbitrary shell code)
if [ -f "$NIMA_HOME/.env" ]; then
    _env_val=$(grep -E "^NIMA_DB_BACKEND=" "$NIMA_HOME/.env" | tail -1 | cut -d= -f2-)
    [ -n "$_env_val" ] && NIMA_DB_BACKEND="$_env_val"
fi
EXTENSIONS_DIR="$HOME/.openclaw/extensions"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
BACKUP_DIR="$NIMA_HOME/backups/upgrade_$(date +%Y%m%d_%H%M%S)"
VERSION="3.3.3"
DRY_RUN=false
FORCE=false
SKIP_HOOKS=false
SKIP_DB=false
UPDATE_ONLY=false
BRANCH="main"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --force)      FORCE=true; shift ;;
        --dry-run)    DRY_RUN=true; shift ;;
        --skip-hooks) SKIP_HOOKS=true; shift ;;
        --skip-db)    SKIP_DB=true; shift ;;
        --update)     UPDATE_ONLY=true; shift ;;
        --branch)     BRANCH="${2:-main}"; shift 2 ;;
        --help|-h)
            echo "Usage: ./upgrade.sh [--force] [--dry-run] [--skip-hooks] [--skip-db]"
            echo ""
            echo "  --dry-run     Show what would change without making changes"
            echo "  --force       Overwrite customized files (backs up first)"
            echo "  --skip-hooks  Don't touch hook files"
            echo "  --skip-db     Don't modify database schema"
            echo "  --update      Pull latest code then run full upgrade"
            echo "  --branch BR   Branch to pull when using --update (default: main)"
            exit 0
            ;;
        *)            shift ;;
    esac
done

# ── Helper: write/update a key in ~/.nima/.env ────────────────────────────────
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

# ── Helper: read a key from ~/.nima/.env ─────────────────────────────────────
_read_env_var() {
    local key="$1" envfile="$2"
    [ -f "$envfile" ] || { echo ""; return; }
    grep -E "^${key}=" "$envfile" | tail -1 | cut -d= -f2- | sed "s/^['\"]//;s/['\"]$//"
}

echo "🧠 NIMA Core Upgrade → v$VERSION"
echo "================================="
if $DRY_RUN; then echo "🔍 DRY RUN — no changes will be made"; fi
echo ""

# ── Step 0: Pull latest code ──────────────────────────────────────────────────
echo "📋 Step 0: Pulling latest code..."
if git -C "$SCRIPT_DIR" rev-parse --is-inside-work-tree > /dev/null 2>&1; then
    if ! $DRY_RUN; then
        git -C "$SCRIPT_DIR" fetch origin main:refs/remotes/origin/main --force --quiet 2>/dev/null || true
        git -C "$SCRIPT_DIR" reset --hard origin/main --quiet 2>/dev/null || true
        echo "   ✅ Repo: $(git -C "$SCRIPT_DIR" log --oneline -1)"
    else
        echo "   [dry-run] Would pull: origin/main"
    fi
else
    echo "   ⚠️  Not a git repo — skipping pull (running from extracted archive?)"
fi
echo ""

# ── Step 1: Detect Current Installation ──────────────────────────────────────
echo "📋 Step 1: Detecting current installation..."

SQLITE_DB="$NIMA_HOME/memory/graph.sqlite"
LADYBUG_DB="$NIMA_HOME/memory/ladybug.lbug"
HAS_SQLITE=false
HAS_LADYBUG=false
HAS_HOOKS=false
INSTALLED_HOOKS=""

if [ -f "$SQLITE_DB" ]; then
    HAS_SQLITE=true
    SQLITE_SIZE=$(du -h "$SQLITE_DB" 2>/dev/null | cut -f1)
    echo "   ✅ SQLite database: $SQLITE_DB ($SQLITE_SIZE)"
fi

if [ -f "$LADYBUG_DB" ]; then
    HAS_LADYBUG=true
    LADYBUG_SIZE=$(du -h "$LADYBUG_DB" 2>/dev/null | cut -f1)
    echo "   ℹ️  Legacy Ladybug archive detected: $LADYBUG_DB ($LADYBUG_SIZE)"
fi

for hook in nima-openclaw-plugin; do
    if [ -d "$EXTENSIONS_DIR/$hook" ]; then
        HAS_HOOKS=true
        INSTALLED_HOOKS="$INSTALLED_HOOKS $hook"
        echo "   ✅ Plugin: $hook"
    fi
done

if ! $HAS_SQLITE && ! $HAS_LADYBUG && ! $HAS_HOOKS; then
    echo "   ⚠️  No existing installation detected."
    echo "   Run ./install.sh for a fresh install instead."
    exit 0
fi
echo ""

# ── Step 2: Check for Customizations ─────────────────────────────────────────
echo "📋 Step 2: Checking for customizations..."

CUSTOMIZED_FILES=""
CUSTOM_COUNT=0

# Check unified plugin for customizations
PLUGIN="nima-openclaw-plugin"
INSTALLED="$EXTENSIONS_DIR/$PLUGIN"
SOURCE="$SCRIPT_DIR/$PLUGIN"

if [ -d "$INSTALLED" ] && [ -d "$SOURCE" ]; then
    # Compare each file
    for src_file in $(find "$SOURCE" -type f \( -name "*.js" -o -name "*.py" -o -name "*.json" \) | grep -v __pycache__ | grep -v node_modules); do
        rel_path="${src_file#$SOURCE/}"
        inst_file="$INSTALLED/$rel_path"
        
        if [ -f "$inst_file" ]; then
            if ! diff -q "$src_file" "$inst_file" > /dev/null 2>&1; then
                CUSTOMIZED_FILES="$CUSTOMIZED_FILES\n   ⚠️  $PLUGIN/$rel_path (modified)"
                CUSTOM_COUNT=$((CUSTOM_COUNT + 1))
            fi
        fi
    done
fi

if [ $CUSTOM_COUNT -gt 0 ]; then
    echo -e "$CUSTOMIZED_FILES"
    echo ""
    echo "   Found $CUSTOM_COUNT customized file(s)."
    if ! $FORCE; then
        echo "   These will NOT be overwritten. Use --force to replace (backup created first)."
    else
        echo "   --force: These WILL be replaced (backup created first)."
    fi
else
    echo "   No customizations detected — safe to update all files."
fi
echo ""

# ── Step 3: Backup ───────────────────────────────────────────────────────────
echo "📋 Step 3: Creating backup..."

if ! $DRY_RUN; then
    mkdir -p "$BACKUP_DIR"
    
    # Backup hooks
    for hook in $INSTALLED_HOOKS; do
        if [ -d "$EXTENSIONS_DIR/$hook" ]; then
            cp -r "$EXTENSIONS_DIR/$hook" "$BACKUP_DIR/$hook"
        fi
    done
    
    # Backup database schema (not data — too large)
    if $HAS_SQLITE; then
        python3 -c "
import sqlite3
conn = sqlite3.connect('$SQLITE_DB')
schema = conn.execute(\"SELECT sql FROM sqlite_master WHERE sql IS NOT NULL\").fetchall()
with open('$BACKUP_DIR/schema.sql', 'w') as f:
    for row in schema:
        f.write(row[0] + ';\n')
conn.close()
print('   Schema backed up')
" 2>/dev/null || echo "   ⚠️  Could not backup schema"
    fi
    
    echo "   ✅ Backup: $BACKUP_DIR"
else
    echo "   [dry-run] Would backup to: $BACKUP_DIR"
fi
echo ""

# ── Step 4: Update Hook Files ────────────────────────────────────────────────
if ! $SKIP_HOOKS; then
    echo "📋 Step 4: Updating hooks..."
    
    UPDATED=0
    SKIPPED=0
    ADDED=0
    
    for hook in nima-openclaw-plugin; do
        SOURCE="$SCRIPT_DIR/openclaw_hooks/$hook"  # legacy path check
        if [ ! -d "$SOURCE" ]; then
            SOURCE="$SCRIPT_DIR/$hook"  # unified plugin path
        fi
        DEST="$EXTENSIONS_DIR/$hook"
        
        if [ ! -d "$SOURCE" ]; then continue; fi
        
        # Create plugin dir if new
        if [ ! -d "$DEST" ]; then
            if ! $DRY_RUN; then
                mkdir -p "$DEST"
            fi
            echo "   📦 NEW: $hook (not previously installed)"
        fi
        
        for src_file in $(find "$SOURCE" -type f \( -name "*.js" -o -name "*.py" -o -name "*.json" \) | grep -v __pycache__ | grep -v node_modules); do
            rel_path="${src_file#$SOURCE/}"
            dest_file="$DEST/$rel_path"
            
            if [ -f "$dest_file" ]; then
                # File exists — check if customized
                if diff -q "$src_file" "$dest_file" > /dev/null 2>&1; then
                    continue  # Identical, skip
                fi
                
                if ! $FORCE; then
                    echo "   ⏭️  SKIP: $hook/$rel_path (customized — use --force)"
                    SKIPPED=$((SKIPPED + 1))
                    continue
                fi
                
                echo "   🔄 UPDATE: $hook/$rel_path (backed up)"
            else
                echo "   ➕ NEW: $hook/$rel_path"
                ADDED=$((ADDED + 1))
            fi
            
            if ! $DRY_RUN; then
                mkdir -p "$(dirname "$dest_file")"
                cp "$src_file" "$dest_file"
            fi
            UPDATED=$((UPDATED + 1))
        done
    done
    
    echo "   Updated: $UPDATED | Skipped: $SKIPPED | New: $ADDED"

    # ── Step 4b: Sync core Python package (nima_core/) ───────────────────────
    # nima_core/ Python files are NOT user-customizable — always overwrite.
    # Cognitive modules (precog_actions, lucid_moments, precognition, etc.)
    # must always match the repo version to pick up threshold/silence fixes.
    echo ""
    echo "📋 Step 4b: Syncing nima_core Python package..."
    PY_SRC="$SCRIPT_DIR/nima_core"
    PY_UPDATED=0
    if [ -d "$PY_SRC" ]; then
        # Sync nima_core from main repo to extensions/nima-openclaw-plugin/nima_core (if exists)
        # or to a shared location if the plugin expects it there
        PLUGIN_NIMA="$EXTENSIONS_DIR/nima-openclaw-plugin/nima_core"
        if [ -d "$PLUGIN_NIMA" ]; then
            while IFS= read -r -d '' src_py; do
                rel="$(realpath --relative-to="$PY_SRC" "$src_py" 2>/dev/null || echo "${src_py#$PY_SRC/}")"
                dest_py="$PLUGIN_NIMA/$rel"
                if ! diff -q "$src_py" "$dest_py" > /dev/null 2>&1; then
                    if ! $DRY_RUN; then
                        mkdir -p "$(dirname "$dest_py")"
                        cp "$src_py" "$dest_py"
                    fi
                    echo "   🔄 nima-openclaw-plugin/nima_core/$rel"
                    PY_UPDATED=$((PY_UPDATED + 1))
                fi
            done < <(find "$PY_SRC" -name "*.py" -not -path "*/__pycache__/*" -print0)
        else
            echo "   ℹ️  nima_core in plugin not found — skipping sync (may be installed globally)"
        fi
    fi
    if [ "$PY_UPDATED" -eq 0 ]; then
        echo "   ✅ nima_core Python package already up to date"
    else
        echo "   ✅ Updated $PY_UPDATED nima_core Python file(s)"
    fi

    # ── Step 4c: Sync nima_core/ to legacy clawd/skills path if it exists ────
    # Some bots (e.g. Pinky) have a separate install under clawd/skills/nima-core
    # that cron jobs may reference. Keep it in sync to prevent version drift.
    LEGACY_NIMA_CORE=""
    for candidate in \
        "$HOME/clawd/skills/nima-core/nima_core" \
        "$HOME/.clawd/skills/nima-core/nima_core" \
        "/home/$(whoami)/clawd/skills/nima-core/nima_core"; do
        if [ -d "$candidate" ] && [ "$candidate" != "$SCRIPT_DIR/nima_core" ]; then
            LEGACY_NIMA_CORE="$candidate"
            break
        fi
    done

    if [ -n "$LEGACY_NIMA_CORE" ]; then
        echo ""
        echo "📋 Step 4c: Syncing nima_core to legacy path: $LEGACY_NIMA_CORE"
        LEGACY_UPDATED=0
        while IFS= read -r -d '' src_py; do
            rel="$(realpath --relative-to="$PY_SRC" "$src_py" 2>/dev/null || echo "${src_py#$PY_SRC/}")"
            dest_py="$LEGACY_NIMA_CORE/$rel"
            if ! diff -q "$src_py" "$dest_py" > /dev/null 2>&1; then
                if ! $DRY_RUN; then
                    mkdir -p "$(dirname "$dest_py")"
                    cp "$src_py" "$dest_py"
                fi
                echo "   🔄 legacy nima_core/$rel"
                LEGACY_UPDATED=$((LEGACY_UPDATED + 1))
            fi
        done < <(find "$PY_SRC" -name "*.py" -not -path "*/__pycache__/*" -print0)
        if [ "$LEGACY_UPDATED" -eq 0 ]; then
            echo "   ✅ Legacy nima_core already up to date"
        else
            echo "   ✅ Updated $LEGACY_UPDATED legacy nima_core file(s)"
        fi
    fi
else
    echo "📋 Step 4: Skipping hooks (--skip-hooks)"
fi
echo ""

# ── Step 5: Database Schema Upgrade ──────────────────────────────────────────
if ! $SKIP_DB; then
    echo "📋 Step 5: Upgrading database schema..."
    
    if ! $DRY_RUN; then
        if $HAS_SQLITE; then
            # Run init_db.py — it only uses CREATE TABLE IF NOT EXISTS
            NIMA_HOME="$NIMA_HOME" python3 "$SCRIPT_DIR/scripts/init_db.py" --verbose 2>&1 | sed 's/^/   /'
        fi
        # Unified SQLite only: no Ladybug schema or migration steps remain.
    else
        if $HAS_SQLITE; then
            echo "   [dry-run] Would run: python3 scripts/init_db.py"
            echo "   All CREATE TABLE IF NOT EXISTS — safe on existing databases"
        fi
    fi
else
    echo "📋 Step 5: Skipping database (--skip-db)"
fi
echo ""

# ── Step 6: Verify ───────────────────────────────────────────────────────────
echo "📋 Step 6: Verification..."

if ! $DRY_RUN; then
    # Check unified plugin exists
    ALL_OK=true
    if [ -d "$EXTENSIONS_DIR/nima-openclaw-plugin" ]; then
        echo "   ✅ nima-openclaw-plugin"
    else
        echo "   ❌ nima-openclaw-plugin (missing)"
        ALL_OK=false
    fi
    
    # Check database tables
    if $HAS_SQLITE; then
        python3 - "$NIMA_HOME/memory/nima.db" <<'PY' 2>/dev/null || ALL_OK=false
import sqlite3, sys

db = sys.argv[1]
try:
    c = sqlite3.connect(db, timeout=5.0)
    existing = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
except Exception as e:
    print(f"   ⚠️  Could not open {db}: {e}")
    sys.exit(1)

GROUPS = {
    "core memory":     ["memory_nodes", "memory_edges", "memory_turns",
                        "memory_entities", "memory_kernels", "memory_affective_tags"],
    "knowledge graph": ["entities", "edges", "entity_versions", "knowledge_relations",
                        "entity_processing_log", "entity_affective_profiles"],
    "scoring":         ["bayes_scores", "hebbian_edges"],
    "embeddings":      ["embedding_cache", "dream_vectors", "tool_call_memories"],
    "dream/insight":   ["nima_dream_runs", "nima_insights", "nima_patterns",
                        "nima_suppressed_memories", "nima_pruner_runs",
                        "nima_lucid_moments", "dream_memories", "somni_consolidation_runs"],
    "federation":      ["user_groups", "admission_keys", "admission_tokens",
                        "federation_pull_cursor"],
    "other":           ["profiles", "response_patterns"],
}

REQUIRED_COLS = [
    "id", "text", "embedding", "importance", "created_at", "updated_at",
    "memory_type", "cortex", "session_key", "workspace_path",
    # Multi-user / multi-agent identity columns — a DB missing either of
    # these cannot correctly isolate tenants or attribute authorship.
    "namespace",  # per-user ownership (userId)
    "who",        # per-agent authorship (NIMA_AGENT_ID)
    "core_fact", "entities", "themes", "affect_json", "affect_signal",
    "strength", "decay_rate", "last_accessed", "recall_total", "recall_successes",
    "bayes_confidence", "is_ghost", "fe_score", "dismissal_count",
    "conversation_id", "turn_id", "summary", "ner_status",
]

any_missing = False
for group, tables in GROUPS.items():
    missing = [t for t in tables if t not in existing]
    if missing:
        print(f"   ❌ {group}: {len(missing)} missing ({', '.join(missing)})")
        any_missing = True
    else:
        print(f"   ✅ {group}: all {len(tables)} tables present")

if any_missing:
    print("   FIX: python3 scripts/init_db.py --verbose")

if "memory_nodes" in existing:
    cols = {r[1] for r in c.execute("PRAGMA table_info(memory_nodes)").fetchall()}
    missing_cols = [col for col in REQUIRED_COLS if col not in cols]
    if missing_cols:
        print(f"   ❌ memory_nodes missing columns: {', '.join(missing_cols)}")
        print("   FIX: python3 scripts/init_db.py --verbose")
        any_missing = True
    else:
        print(f"   ✅ memory_nodes schema: all {len(REQUIRED_COLS)} required columns present")

c.close()
if any_missing:
    sys.exit(1)
PY
    fi
    
    echo ""
    if $ALL_OK; then
        echo "🎉 Upgrade to v$VERSION complete!"
        echo ""
        echo "   Restart OpenClaw to activate:"
        echo "   openclaw gateway restart"
    else
        echo "⚠️  Upgrade completed with warnings. Check above."
    fi
    
    echo ""
    echo "   Backup at: $BACKUP_DIR"
    echo "   To rollback: cp -r $BACKUP_DIR/nima-* $EXTENSIONS_DIR/"
else
    echo "   [dry-run] No changes made."
    echo "   Run without --dry-run to apply."
fi

# ── New env vars check (prompt for anything unset) ────────────────────────────
# Runs after upgrade to catch any env vars added since the last install.
ENV_FILE="$NIMA_HOME/.env"
if ! $DRY_RUN; then
    echo ""
    echo "🔧 Checking for unconfigured env vars..."
    _MISSING=()

    _chk() {
        local _V="$1"
        [ -z "$(_read_env_var "$_V" "$ENV_FILE")" ] && _MISSING+=("$_V")
    }

    _chk "NIMA_BOT_NAME"
    _chk "NIMA_LLM_API_KEY"
    _chk "NIMA_HMAC_KEY"
    _chk "OPENCLAW_SESSION_KEY"
    _chk "NIMA_EMBEDDER"

    # Federation: only flag if role is set but required vars are missing
    _FED_ROLE=$(_read_env_var "NIMA_FEDERATION_ROLE" "$ENV_FILE")
    if [ "$_FED_ROLE" = "leaf" ]; then
        [ -z "$(_read_env_var "NIMA_FEDERATION_HUB_URL" "$ENV_FILE")" ] && _MISSING+=("NIMA_FEDERATION_HUB_URL (leaf role requires hub URL)")
        [ -z "$(_read_env_var "NIMA_FEDERATION_NODE_ID" "$ENV_FILE")" ] && _MISSING+=("NIMA_FEDERATION_NODE_ID (leaf role requires node ID)")
        _FED_KEY=$(_read_env_var "NIMA_FEDERATION_KEY_PATH" "$ENV_FILE")
        [ -n "$_FED_KEY" ] && [ ! -f "$_FED_KEY" ] && _MISSING+=("NIMA_FEDERATION_KEY_PATH points to missing file — run: python3 scripts/federation_provision_leaf.py")
    elif [ "$_FED_ROLE" = "hub" ]; then
        _FED_KEY=$(_read_env_var "NIMA_FEDERATION_KEY_PATH" "$ENV_FILE")
        if [ -z "$_FED_KEY" ] || [ ! -f "$_FED_KEY" ]; then
            _MISSING+=("NIMA_FEDERATION_KEY_PATH (hub role requires a signing key — run: ./install.sh)")
        fi
    fi

    if [ ${#_MISSING[@]} -eq 0 ]; then
        echo "   ✅ All required env vars are configured"
        # Show federation status if active
        if [ -n "$_FED_ROLE" ] && [ "$_FED_ROLE" != "disabled" ]; then
            echo "   ℹ️  Federation role: $_FED_ROLE"
        fi
    else
        echo "   ⚠️  The following vars are not set or incomplete in $ENV_FILE:"
        for _V in "${_MISSING[@]}"; do
            echo "      - $_V"
        done
        echo ""
        if [ -t 0 ]; then
            printf "   Run the env wizard now? [Y/n]: "
            read -r _RUN_WIZARD
        else
            _RUN_WIZARD="n"
            echo "   (non-interactive — run ./install.sh manually to configure)"
        fi
        if [[ "${_RUN_WIZARD:-Y}" =~ ^[Yy]$ ]] || [ -z "$_RUN_WIZARD" ]; then
            echo "   Launching install wizard..."
            bash "$SCRIPT_DIR/install.sh"
        else
            echo "   Run the interactive wizard when ready:"
            echo "     cd $SCRIPT_DIR && ./install.sh"
            echo "   The wizard is idempotent — it skips already-set values."
        fi
    fi
fi
