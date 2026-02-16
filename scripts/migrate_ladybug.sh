#!/bin/bash
# NIMA LadybugDB Migration - Full Automated Script
# 
# This script performs the complete migration from SQLite to LadybugDB.
# 
# Usage:
#   ./migrate_ladybug.sh           # Full migration
#   ./migrate_ladybug.sh --dry-run # Preview only
#   ./migrate_ladybug.sh --verify  # Verify existing migration
#   ./migrate_ladybug.sh --rollback # Rollback to SQLite
#
# Author: Lilu
# Date: 2026-02-15

set -e  # Exit on any error

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

# Paths
NIMA_HOME="$HOME/.nima"
MEMORY_DIR="$NIMA_HOME/memory"
BACKUP_DIR="$MEMORY_DIR/backups"
SQLITE_DB="$MEMORY_DIR/graph.sqlite"
LADYBUG_DB="$MEMORY_DIR/ladybug.lbug"
WORKSPACE="$HOME/.openclaw/workspace"
VENV_DIR="$WORKSPACE/.venv"
HOOKS_DIR="$WORKSPACE/nima-core/openclaw_hooks"

# Parse arguments
DRY_RUN=false
VERIFY_ONLY=false
ROLLBACK=false

for arg in "$@"; do
    case $arg in
        --dry-run)
            DRY_RUN=true
            ;;
        --verify)
            VERIFY_ONLY=true
            ;;
        --rollback)
            ROLLBACK=true
            ;;
        *)
            echo "Unknown argument: $arg"
            echo "Usage: $0 [--dry-run] [--verify] [--rollback]"
            exit 1
            ;;
    esac
done

log_info() {
    echo -e "${BLUE}ℹ️  $1${NC}"
}

log_success() {
    echo -e "${GREEN}✅ $1${NC}"
}

log_warn() {
    echo -e "${YELLOW}⚠️  $1${NC}"
}

log_error() {
    echo -e "${RED}❌ $1${NC}"
}

# ====================
# ROLLBACK MODE
# ====================
if [ "$ROLLBACK" = true ]; then
    echo -e "${YELLOW}🔄 ROLLBACK MODE${NC}"
    echo ""
    
    # Find most recent backup
    LATEST_BACKUP=$(ls -t "$BACKUP_DIR"/graph.sqlite.* 2>/dev/null | head -1)
    
    if [ -z "$LATEST_BACKUP" ]; then
        log_error "No backup found in $BACKUP_DIR"
        exit 1
    fi
    
    echo "Latest backup: $LATEST_BACKUP"
    read -p "Restore this backup? (y/N) " -n 1 -r
    echo
    
    if [[ $REPLY =~ ^[Yy]$ ]]; then
        log_info "Stopping gateway..."
        openclaw gateway stop 2>/dev/null || true
        
        log_info "Disabling LadybugDB in recall hook..."
        sed -i '' 's/const USE_LADYBUG = true/const USE_LADYBUG = false/' \
            "$HOME/.openclaw/extensions/nima-recall-live/index.js" 2>/dev/null || true
        
        log_info "Restoring SQLite backup..."
        cp "$LATEST_BACKUP" "$SQLITE_DB"
        
        log_info "Removing LadybugDB..."
        rm -f "$LADYBUG_DB"
        rm -f "$MEMORY_DIR/migration.state"
        
        log_info "Starting gateway..."
        openclaw gateway start
        
        log_success "Rollback complete!"
    else
        echo "Rollback cancelled."
    fi
    exit 0
fi

# ====================
# MAIN MIGRATION
# ====================
echo ""
echo -e "${BLUE}╔═══════════════════════════════════════════════════════╗${NC}"
echo -e "${BLUE}║     NIMA Memory: SQLite → LadybugDB Migration         ║${NC}"
echo -e "${BLUE}╚═══════════════════════════════════════════════════════╝${NC}"
echo ""

# ====================
# PHASE 0: Pre-flight
# ====================
echo -e "${YELLOW}📦 Phase 0: Pre-flight Preparation${NC}"

# Check SQLite exists
if [ ! -f "$SQLITE_DB" ]; then
    log_error "SQLite database not found at $SQLITE_DB"
    exit 1
fi
log_success "SQLite database found: $(du -h "$SQLITE_DB" | cut -f1)"

# Create backup
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
mkdir -p "$BACKUP_DIR"

if [ "$DRY_RUN" = false ] && [ "$VERIFY_ONLY" = false ]; then
    log_info "Creating backup..."
    cp "$SQLITE_DB" "$BACKUP_DIR/graph.sqlite.$TIMESTAMP"
    log_success "Backup created: $BACKUP_DIR/graph.sqlite.$TIMESTAMP"
fi

# Stop gateway
if [ "$DRY_RUN" = false ] && [ "$VERIFY_ONLY" = false ]; then
    log_info "Stopping gateway..."
    openclaw gateway stop 2>/dev/null || true
    log_success "Gateway stopped"
fi

# Setup venv and install dependencies
log_info "Setting up Python environment..."
cd "$WORKSPACE"

if [ ! -d "$VENV_DIR" ]; then
    python3 -m venv "$VENV_DIR"
fi

source "$VENV_DIR/bin/activate"

# Check if real_ladybug is installed
if ! python3 -c "import real_ladybug" 2>/dev/null; then
    log_info "Installing real_ladybug..."
    pip install real-ladybug==0.14.1 voyageai -q
fi
log_success "Python dependencies ready"

# Verify installation
LADYBUG_VERSION=$(python3 -c "import real_ladybug; print(real_ladybug.__version__)" 2>/dev/null || echo "unknown")
log_info "real_ladybug version: $LADYBUG_VERSION"

# ====================
# VERIFY ONLY MODE
# ====================
if [ "$VERIFY_ONLY" = true ]; then
    echo ""
    echo -e "${YELLOW}🔍 Verification Mode${NC}"
    
    cd "$HOOKS_DIR/nima-memory"
    python3 migrate_to_ladybug.py --verify
    
    exit 0
fi

# ====================
# PHASE 1: Data Integrity Fixes
# ====================
echo ""
echo -e "${YELLOW}🔧 Phase 1: Data Integrity Fixes${NC}"

if [ "$DRY_RUN" = false ]; then
    # Run integrity audit first
    log_info "Running integrity audit..."
    sqlite3 "$SQLITE_DB" < "$MEMORY_DIR/integrity_audit.sql" 2>/dev/null || true
    
    # Fix orphan edges
    log_info "Removing orphan edges..."
    sqlite3 "$SQLITE_DB" << 'SQL'
DELETE FROM memory_edges WHERE source_id NOT IN (SELECT id FROM memory_nodes);
DELETE FROM memory_edges WHERE target_id NOT IN (SELECT id FROM memory_nodes);
SQL
    log_success "Orphan edges removed"
    
    # Fix orphan turns
    log_info "Fixing orphan turns..."
    sqlite3 "$SQLITE_DB" << 'SQL'
UPDATE memory_turns SET input_node_id = NULL 
    WHERE input_node_id IS NOT NULL 
      AND input_node_id NOT IN (SELECT id FROM memory_nodes);
UPDATE memory_turns SET contemplation_node_id = NULL 
    WHERE contemplation_node_id IS NOT NULL 
      AND contemplation_node_id NOT IN (SELECT id FROM memory_nodes);
UPDATE memory_turns SET output_node_id = NULL 
    WHERE output_node_id IS NOT NULL 
      AND output_node_id NOT IN (SELECT id FROM memory_nodes);
SQL
    log_success "Orphan turns fixed"
    
    # Vacuum
    log_info "Vacuuming database..."
    sqlite3 "$SQLITE_DB" "VACUUM;"
    log_success "Database vacuumed"
else
    log_warn "DRY RUN: Would fix orphan edges and turns"
fi

# ====================
# PHASE 2: Migration
# ====================
echo ""
echo -e "${YELLOW}🚀 Phase 2: Migration to LadybugDB${NC}"

if [ "$DRY_RUN" = false ]; then
    # Remove old LadybugDB
    rm -f "$LADYBUG_DB"
    rm -f "$MEMORY_DIR/migration.state"
    log_info "Cleared old migration state"
fi

cd "$HOOKS_DIR/nima-memory"

if [ "$DRY_RUN" = true ]; then
    log_info "Running migration in dry-run mode..."
    python3 migrate_to_ladybug.py --dry-run --batch-size 500
else
    log_info "Running full migration..."
    python3 migrate_to_ladybug.py --reset --batch-size 500
fi

# ====================
# PHASE 3: Verification
# ====================
echo ""
echo -e "${YELLOW}✅ Phase 3: Verification${NC}"

if [ "$DRY_RUN" = false ]; then
    python3 migrate_to_ladybug.py --verify
fi

# ====================
# PHASE 4: Enable LadybugDB
# ====================
echo ""
echo -e "${YELLOW}🔌 Phase 4: Enable LadybugDB Backend${NC}"

if [ "$DRY_RUN" = false ]; then
    # Update recall hook to use LadybugDB
    RECALL_HOOK="$HOME/.openclaw/extensions/nima-recall-live/index.js"
    if [ -f "$RECALL_HOOK" ]; then
        if grep -q "const USE_LADYBUG = false" "$RECALL_HOOK"; then
            sed -i '' 's/const USE_LADYBUG = false/const USE_LADYBUG = true/' "$RECALL_HOOK"
            log_success "Enabled LadybugDB in recall hook"
        else
            log_info "LadybugDB already enabled in recall hook"
        fi
    fi
    
    # Start gateway
    log_info "Starting gateway..."
    openclaw gateway start
    log_success "Gateway started"
fi

# ====================
# SUMMARY
# ====================
echo ""
echo -e "${GREEN}╔═══════════════════════════════════════════════════════╗${NC}"
echo -e "${GREEN}║              Migration Complete!                       ║${NC}"
echo -e "${GREEN}╚═══════════════════════════════════════════════════════╝${NC}"
echo ""

if [ "$DRY_RUN" = true ]; then
    echo "This was a DRY RUN. No changes were made."
    echo "Run without --dry-run to perform actual migration."
else
    echo "Database migrated: $LADYBUG_DB"
    echo "Backup location: $BACKUP_DIR/graph.sqlite.$TIMESTAMP"
    echo ""
    echo "To rollback: $0 --rollback"
fi
