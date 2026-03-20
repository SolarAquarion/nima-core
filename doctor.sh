#!/bin/bash
# NIMA Doctor — Diagnose installation issues
# Usage: ./doctor.sh
#
# Run this if NIMA isn't working. It checks everything and tells you
# exactly what's wrong and how to fix it.

echo "🩺 NIMA Doctor — Checking your installation..."
echo "================================================"
echo ""

NIMA_HOME="${NIMA_HOME:-$HOME/.nima}"
EXTENSIONS_DIR="$HOME/.openclaw/extensions"
REQUIRED_ISSUES=0
OPTIONAL_ISSUES=0
FEATURE_ISSUES=0

# ══════════════════════════════════════════════════════════════════════════════
# REQUIRED — Core dependencies that NIMA cannot run without
# ══════════════════════════════════════════════════════════════════════════════
echo "━━━ REQUIRED ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

# ── Python ───────────────────────────────────────────────────────────────────
echo "🐍 Python"
if command -v python3 &> /dev/null; then
    PY_VERSION=$(python3 --version 2>&1)
    echo "   ✅ $PY_VERSION"
    # Check numpy/pandas only if python3 is available
    python3 -c "import numpy" 2>/dev/null && echo "   ✅ numpy" || { echo "   ❌ numpy missing (pip install numpy)"; REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1)); }
    python3 -c "import pandas" 2>/dev/null && echo "   ✅ pandas" || { echo "   ❌ pandas missing (pip install pandas)"; REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1)); }
else
    echo "   ❌ Python 3 not found"
    echo "   FIX: Install Python 3.9+ (brew install python3 / apt install python3)"
    REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1))
fi
echo ""

# ── Node.js ──────────────────────────────────────────────────────────────────
echo "📦 Node.js"
if command -v node &> /dev/null; then
    echo "   ✅ Node $(node -v)"
else
    echo "   ❌ Node.js not found"
    echo "   FIX: Install Node.js 18+ (brew install node / nvm install 22)"
    REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1))
fi
echo ""

# ── Data Directory ───────────────────────────────────────────────────────────
echo "📂 Data Directory ($NIMA_HOME)"
if [ -d "$NIMA_HOME" ]; then
    echo "   ✅ Exists"
else
    echo "   ❌ Missing"
    echo "   FIX: mkdir -p $NIMA_HOME/memory $NIMA_HOME/affect $NIMA_HOME/logs"
    REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1))
fi

if [ -d "$NIMA_HOME/memory" ]; then
    echo "   ✅ memory/ exists"
else
    echo "   ❌ memory/ missing"
    echo "   FIX: mkdir -p $NIMA_HOME/memory"
    REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1))
fi
echo ""

# ── Databases ────────────────────────────────────────────────────────────────
echo "🗄️  Databases"

SQLITE_DB="$NIMA_HOME/memory/graph.sqlite"
if [ -f "$SQLITE_DB" ]; then
    SIZE=$(du -h "$SQLITE_DB" | cut -f1)
    echo "   ✅ SQLite: $SQLITE_DB ($SIZE)"
    
    # Check tables
    TABLES=$(python3 -c "
import sqlite3
conn = sqlite3.connect('$SQLITE_DB')
tables = [r[0] for r in conn.execute(\"SELECT name FROM sqlite_master WHERE type='table'\").fetchall()]
print(' '.join(tables))
conn.close()
" 2>/dev/null)
    
    REQUIRED_TABLES="memory_nodes memory_edges memory_turns"
    DREAM_TABLES="nima_insights nima_patterns nima_dream_runs nima_suppressed_memories nima_pruner_runs nima_lucid_moments"
    
    for t in $REQUIRED_TABLES; do
        if echo "$TABLES" | grep -q "$t"; then
            echo "   ✅ Table: $t"
        else
            echo "   ❌ Table: $t MISSING"
            echo "      FIX: python3 scripts/init_db.py --verbose"
            REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1))
        fi
    done
    
    MISSING_DREAM=0
    for t in $DREAM_TABLES; do
        if ! echo "$TABLES" | grep -q "$t"; then
            MISSING_DREAM=$((MISSING_DREAM + 1))
        fi
    done
    if [ $MISSING_DREAM -gt 0 ]; then
        echo "   ⚠️  $MISSING_DREAM dream tables missing (v3.1.0 feature)"
        echo "      FIX: python3 scripts/init_db.py --verbose"
    else
        echo "   ✅ All 6 dream tables present"
    fi
    
    # Check FTS
    if echo "$TABLES" | grep -q "memory_fts"; then
        echo "   ✅ Full-text search (FTS5) enabled"
    else
        echo "   ⚠️  FTS5 missing — text search won't work"
        echo "      FIX: python3 scripts/init_db.py --verbose"
        REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1))
    fi
    
    # Row counts
    python3 -c "
import sqlite3
conn = sqlite3.connect('$SQLITE_DB')
try:
    nodes = conn.execute('SELECT count(*) FROM memory_nodes').fetchone()[0]
    embedded = conn.execute('SELECT count(*) FROM memory_nodes WHERE embedding IS NOT NULL').fetchone()[0]
    print(f'   📊 {nodes} memories, {embedded} with embeddings ({100*embedded//max(nodes,1)}%)')
except:
    pass
conn.close()
" 2>/dev/null
    
    # Check themes column (v3.3.3 schema)
    python3 -c "
import sqlite3
conn = sqlite3.connect('$SQLITE_DB')
cols = [c[1] for c in conn.execute('PRAGMA table_info(memory_nodes)').fetchall()]
if 'themes' in cols:
    print('   ✅ Schema: themes column present (v3.3.3)')
else:
    print('   ❌ Schema: themes column MISSING')
    print('      FIX: python3 nima_core/scripts/migrate_themes.py')
conn.close()
" 2>/dev/null

else
    echo "   ❌ SQLite not found at $SQLITE_DB"
    echo "      FIX: python3 scripts/init_db.py --verbose"
    REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1))
fi
echo ""

# ── Hooks ────────────────────────────────────────────────────────────────────
echo "🔌 Hooks ($EXTENSIONS_DIR)"

for hook in nima-memory nima-recall-live nima-affect; do
    HOOK_DIR="$EXTENSIONS_DIR/$hook"
    if [ -d "$HOOK_DIR" ]; then
        # Check for required files
        case $hook in
            nima-memory)
                REQUIRED="index.js openclaw.plugin.json ladybug_store.py"
                ;;
            nima-recall-live)
                REQUIRED="index.js openclaw.plugin.json lazy_recall.py"
                ;;
            nima-affect)
                REQUIRED="index.js openclaw.plugin.json vader-affect.js"
                ;;
        esac
        
        ALL_PRESENT=true
        MISSING=""
        for f in $REQUIRED; do
            if [ ! -f "$HOOK_DIR/$f" ]; then
                ALL_PRESENT=false
                MISSING="$MISSING $f"
            fi
        done
        
        if $ALL_PRESENT; then
            echo "   ✅ $hook — all files present"
        else
            echo "   ⚠️  $hook — missing:$MISSING"
            echo "      FIX: cp -r openclaw_hooks/$hook $EXTENSIONS_DIR/"
            REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1))
        fi
    else
        echo "   ❌ $hook — not installed"
        echo "      FIX: cp -r openclaw_hooks/$hook $EXTENSIONS_DIR/"
        REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1))
    fi
done

# Check shared utils directory (required by nima-recall-live)
UTILS_DIR="$EXTENSIONS_DIR/utils"
if [ -d "$UTILS_DIR" ] && [ -f "$UTILS_DIR/async-python.js" ]; then
    echo "   ✅ utils/async-python.js — present"
else
    echo "   ❌ utils/async-python.js — MISSING (nima-recall-live will crash!)"
    echo "      FIX: cp -r openclaw_hooks/utils $EXTENSIONS_DIR/"
    REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1))
fi
echo ""

# ── OpenClaw Config ──────────────────────────────────────────────────────────
echo "⚙️  OpenClaw Config"

CONFIG="$HOME/.openclaw/openclaw.json"
if [ -f "$CONFIG" ]; then
    HOOK_ISSUES=$(python3 -c "
import json
count = 0
with open('$CONFIG') as f:
    cfg = json.load(f)
plugins = cfg.get('plugins', {}).get('entries', {})
hooks = ['nima-memory', 'nima-recall-live', 'nima-affect']
for h in hooks:
    if h in plugins:
        enabled = plugins[h].get('enabled', True)
        status = '✅' if enabled else '⚠️  disabled'
        print(f'   {status} {h} in config')
        if not enabled:
            count += 1
    else:
        print(f'   ❌ {h} NOT in config')
        print(f'      FIX: Add to plugins.entries in openclaw.json')
        count += 1
print(f'HOOK_ISSUE_COUNT={count}')
" 2>/dev/null || echo "   ⚠️  Could not parse config")
    HOOK_COUNT=$(echo "$HOOK_ISSUES" | grep -o 'HOOK_ISSUE_COUNT=[0-9]*' | cut -d= -f2)
    echo "$HOOK_ISSUES" | grep -v 'HOOK_ISSUE_COUNT='
    if [ -n "$HOOK_COUNT" ] && [ "$HOOK_COUNT" -gt 0 ] 2>/dev/null; then
        REQUIRED_ISSUES=$((REQUIRED_ISSUES + HOOK_COUNT))
    fi
else
    echo "   ❌ Config not found at $CONFIG"
    REQUIRED_ISSUES=$((REQUIRED_ISSUES + 1))
fi
echo ""

# ══════════════════════════════════════════════════════════════════════════════
# OPTIONAL — Enhance performance but not strictly required
# ══════════════════════════════════════════════════════════════════════════════
echo "━━━ OPTIONAL ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

# ── Embedding Provider ───────────────────────────────────────────────────────
echo "🔤 Embeddings"
EMBEDDER="${NIMA_EMBEDDER:-local}"
echo "   Provider: $EMBEDDER"

case $EMBEDDER in
    voyage)
        if [ -n "$VOYAGE_API_KEY" ]; then
            echo "   ✅ VOYAGE_API_KEY is set"
        else
            echo "   ❌ VOYAGE_API_KEY not set"
            echo "      FIX: export VOYAGE_API_KEY=pa-xxx"
            OPTIONAL_ISSUES=$((OPTIONAL_ISSUES + 1))
        fi
        ;;
    openai)
        if [ -n "$OPENAI_API_KEY" ]; then
            echo "   ✅ OPENAI_API_KEY is set"
        else
            echo "   ❌ OPENAI_API_KEY not set"
            OPTIONAL_ISSUES=$((OPTIONAL_ISSUES + 1))
        fi
        ;;
    local)
        echo "   ✅ Using local embeddings (no API key needed)"
        ;;
    ollama)
        echo "   ✅ Using Ollama (${NIMA_OLLAMA_MODEL:-nomic-embed-text})"
        ;;
esac
echo ""

# ── LadybugDB (optional backend) ─────────────────────────────────────────────
echo "🐞 LadybugDB"
LADYBUG_DB="$NIMA_HOME/memory/ladybug.lbug"
if [ -f "$LADYBUG_DB" ]; then
    SIZE=$(du -h "$LADYBUG_DB" | cut -f1)
    echo "   ✅ LadybugDB: $LADYBUG_DB ($SIZE)"
    
    # Check themes column in ladybug too
    python3 -c "
import sqlite3
conn = sqlite3.connect('$LADYBUG_DB')
cols = [c[1] for c in conn.execute('PRAGMA table_info(memory_nodes)').fetchall()]
if 'themes' in cols:
    print('   ✅ Schema: themes column present')
else:
    print('   ❌ Schema: themes column MISSING (run migrate_themes.py)')
conn.close()
" 2>/dev/null
    
    # Test LOAD VECTOR
    python3 -c "
import real_ladybug as lb
db = lb.Database('$LADYBUG_DB')
conn = lb.Connection(db)
try:
    conn.execute('LOAD VECTOR')
    print('   ✅ LOAD VECTOR: works (mutations safe)')
except Exception as e:
    print(f'   ⚠️  LOAD VECTOR failed: {e}')
    print('      This means SET/CREATE/DELETE will SIGSEGV!')
nodes = list(conn.execute('MATCH (n:MemoryNode) RETURN count(n)'))[0][0]
ghosts = list(conn.execute('MATCH (n:MemoryNode) WHERE n.is_ghost = true RETURN count(n)'))[0][0]
print(f'   📊 {nodes} nodes, {ghosts} ghosted')
" 2>/dev/null || echo "   ⚠️  Could not connect to LadybugDB"
else
    echo "   ℹ️  Not installed (optional — needed for LadybugDB backend)"
    python3 -c "import real_ladybug; print(f'   ✅ real_ladybug {real_ladybug.version} available')" 2>/dev/null || \
        echo "   ℹ️  real_ladybug not installed (pip install real-ladybug)"
fi
echo ""

# ══════════════════════════════════════════════════════════════════════════════
# FEATURES — Advanced capabilities (v3.x+)
# ══════════════════════════════════════════════════════════════════════════════
echo "━━━ FEATURES ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

# ── VSA / Sparse Retrieval (v3.3.3) ─────────────────────────────────────────
echo "🧠 VSA / Sparse Retrieval (v3.3.3)"

SPARSE_INDEX="$NIMA_HOME/storage/data/sparse_index.pt"
if [ -f "$SPARSE_INDEX" ]; then
    SIZE=$(du -h "$SPARSE_INDEX" | cut -f1)
    echo "   ✅ Sparse index: $SPARSE_INDEX ($SIZE)"
    
    # Check if index is valid (has projections)
    python3 -c "
import torch
try:
    state = torch.load('$SPARSE_INDEX', map_location='cpu', weights_only=True)
    dims = state.get('dimensions', 0)
    active = state.get('active_dims', 0)
    print(f'   ✅ Sparse VSA: {dims:,}D, {active:,} active dims ({100*active//max(dims,1)}%)')
except Exception as e:
    print(f'   ❌ Sparse index corrupted: {e}')
    print('      FIX: python3 nima_core/cognition/sparse_retrieval.py --rebuild')
" 2>/dev/null
else
    echo "   ⚠️  Sparse index not found"
    echo "      FIX: python3 nima_core/cognition/sparse_retrieval.py --rebuild"
    FEATURE_ISSUES=$((FEATURE_ISSUES + 1))
fi
echo ""

# ── FAISS Semantic Index ─────────────────────────────────────────────────────
echo "🔢 FAISS Semantic Index"
FAISS_INDEX="$NIMA_HOME/memory/embedding_index.npy"
if [ -f "$FAISS_INDEX" ]; then
    SIZE=$(du -h "$FAISS_INDEX" | cut -f1)
    echo "   ✅ FAISS index: $FAISS_INDEX ($SIZE)"
    
    # Verify FAISS index dimensions
    python3 -c "
import numpy as np
try:
    idx = np.load('$FAISS_INDEX')
    print(f'   ✅ FAISS: {idx.shape[0]:,} vectors, {idx.shape[1]:,}D embeddings')
except Exception as e:
    print(f'   ❌ FAISS index corrupted: {e}')
" 2>/dev/null
else
    echo "   ℹ️  FAISS index not found (build with build_embedding_index.py)"
fi
echo ""

# ── Hybrid Search Test ───────────────────────────────────────────────────────
echo "🔍 Hybrid Search Test"
python3 -c "
import sys
sys.path.insert(0, '$EXTENSIONS_DIR/nima-recall-live')
try:
    from lazy_recall import lazy_recall
    result = lazy_recall('system check', max_results=1, fts_only=True)
    if result.get('memories'):
        print('   ✅ FTS search working')
    else:
        print('   ⚠️  FTS search returned no results (may be empty DB)')
except Exception as e:
    print(f'   ❌ Hybrid search failed: {e}')
    print('      FIX: Check nima-recall-live hook installation')
" 2>&1 | head -5
echo ""

# ══════════════════════════════════════════════════════════════════════════════
# SUMMARY
# ══════════════════════════════════════════════════════════════════════════════
TOTAL_ISSUES=$((REQUIRED_ISSUES + OPTIONAL_ISSUES + FEATURE_ISSUES))

echo "════════════════════════════════════════════════"
echo "📋 Summary:"
if [ $REQUIRED_ISSUES -eq 0 ]; then
    echo "   ✅ Required:  all good"
else
    echo "   ❌ Required:  $REQUIRED_ISSUES issue(s) — NIMA may not work"
fi
if [ $OPTIONAL_ISSUES -eq 0 ]; then
    echo "   ✅ Optional:  all good"
else
    echo "   ⚠️  Optional: $OPTIONAL_ISSUES issue(s) — degraded performance"
fi
if [ $FEATURE_ISSUES -eq 0 ]; then
    echo "   ✅ Features:  all good"
else
    echo "   ℹ️  Features: $FEATURE_ISSUES item(s) — advanced features unavailable"
fi
echo ""
if [ $TOTAL_ISSUES -eq 0 ]; then
    echo "✅ All checks passed! NIMA is healthy."
else
    echo "⚠️  Found $TOTAL_ISSUES total issue(s). See FIX instructions above."
fi
echo ""
echo "Need help? https://github.com/lilubot/nima-core/issues"
