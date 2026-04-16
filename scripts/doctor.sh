#!/bin/bash
# NIMA Doctor — Diagnose installation issues
# Usage: ./scripts/doctor.sh
#
# Run this if NIMA isn't working. It checks everything and tells you
# exactly what's wrong and how to fix it.

echo "🩺 NIMA Doctor — Checking your installation..."
echo "================================================"
echo ""

NIMA_HOME="${NIMA_HOME:-$HOME/.nima}"
# Source user config to pick up NIMA_DB_BACKEND and other settings
[ -f "$NIMA_HOME/.env" ] && . "$NIMA_HOME/.env"
EXTENSIONS_DIR="${EXTENSIONS_DIR:-$HOME/.openclaw/extensions}"
CRON_FILE="${CRON_FILE:-$HOME/.openclaw/cron/jobs.json}"
ISSUES=0
WARNINGS=0

# ── Python ───────────────────────────────────────────────────────────────────
echo "🐍 Python"
if command -v python3 &> /dev/null; then
    PY_VERSION=$(python3 --version 2>&1)
    echo "   ✅ $PY_VERSION"
else
    echo "   ❌ Python 3 not found"
    echo "      FIX: Install Python 3.9+ (brew install python3 / apt install python3)"
    ISSUES=$((ISSUES + 1))
fi

python3 -c "import numpy" 2>/dev/null && echo "   ✅ numpy" || { echo "   ❌ numpy missing"; echo "      FIX: pip install numpy"; ISSUES=$((ISSUES + 1)); }

# sqlean — check availability
python3 -c "import sqlean" 2>/dev/null && echo "   ✅ sqlean" || echo "   ⚠️  sqlean not installed (optional — enhanced SQLite functions)"

# sqlite_vec — check availability
python3 -c "import sqlite_vec" 2>/dev/null && echo "   ✅ sqlite_vec" || echo "   ⚠️  sqlite_vec not installed (optional — native vector search)"
echo ""

# ── uv Environment (Standard) ───────────────────────────────────────────────
echo "🚀 uv Environment (Standard)"

if command -v uv &> /dev/null; then
    UV_VERSION=$(uv --version 2>&1)
    echo "   ✅ uv: $UV_VERSION"
    
    REPO_DIR="${HOME}/.openclaw/workspace/nima-core"
    if [ -d "$REPO_DIR/.venv" ]; then
        echo "   ✅ .venv exists at $REPO_DIR/.venv"
        
        if "$REPO_DIR/.venv/bin/python" -c "import nima_core" 2>/dev/null; then
            echo "   ✅ nima_core importable"
        else
            echo "   ❌ nima_core not importable"
            echo "      FIX: cd $REPO_DIR && uv pip install -e ."
            ISSUES=$((ISSUES + 1))
        fi
        
        if "$REPO_DIR/.venv/bin/python" -c "import sqlean" 2>/dev/null; then
            echo "   ✅ sqlean in .venv"
        else
            echo "   ⚠️  sqlean not in .venv"
            echo "      FIX: cd $REPO_DIR && uv pip install sqlean.py"
        fi

        if "$REPO_DIR/.venv/bin/python" -c "import sqlite_vec" 2>/dev/null; then
            echo "   ✅ sqlite_vec in .venv"
        else
            echo "   ⚠️  sqlite_vec not in .venv"
            echo "      FIX: cd $REPO_DIR && uv pip install sqlite-vec"
        fi
    else
        echo "   ❌ .venv not found at $REPO_DIR/.venv"
        echo "      FIX: cd $REPO_DIR && uv venv .venv && uv pip install -e ."
        echo "      Or run: ./install.sh (fresh) or ./migrate-to-uv.sh (migrate)"
        ISSUES=$((ISSUES + 1))
    fi
else
    echo "   ❌ uv not installed"
    echo "      FIX: curl -LsSf https://astral.sh/uv/install.sh | sh"
    echo "      Then: ./install.sh or ./migrate-to-uv.sh"
    ISSUES=$((ISSUES + 1))
fi
echo ""

# ── Node.js ──────────────────────────────────────────────────────────────────
echo "📦 Node.js"
if command -v node &> /dev/null; then
    echo "   ✅ Node $(node -v)"
else
    echo "   ❌ Node.js not found"
    echo "      FIX: Install Node.js 18+ (brew install node / nvm install 22)"
    ISSUES=$((ISSUES + 1))
fi
echo ""

# ── Data Directory ───────────────────────────────────────────────────────────
echo "📂 Data Directory ($NIMA_HOME)"
for dir in "" /memory /affect /logs /precog_prep; do
    if [ -d "$NIMA_HOME$dir" ]; then
        echo "   ✅ $NIMA_HOME$dir exists"
    else
        if [ -z "$dir" ]; then
            echo "   ❌ $NIMA_HOME missing"
            echo "      FIX: mkdir -p $NIMA_HOME/memory $NIMA_HOME/affect $NIMA_HOME/logs"
            ISSUES=$((ISSUES + 1))
        else
            echo "   ⚠️  $NIMA_HOME$dir missing (will be created on first run)"
        fi
    fi
done
echo ""

# ── Databases ────────────────────────────────────────────────────────────────
echo "🗄️  Databases"

SQLITE_DB="$NIMA_HOME/memory/graph.sqlite"
if [ -f "$SQLITE_DB" ]; then
    SIZE=$(du -h "$SQLITE_DB" | cut -f1)
    echo "   ✅ SQLite: $SQLITE_DB ($SIZE)"

    TABLES=$(python3 -c "
import sqlite3
conn = sqlite3.connect('$SQLITE_DB')
tables = [r[0] for r in conn.execute(\"SELECT name FROM sqlite_master WHERE type='table'\").fetchall()]
print(' '.join(tables))
conn.close()
" 2>/dev/null)

    for t in memory_nodes memory_edges memory_turns memory_fts; do
        if echo "$TABLES" | grep -q "$t"; then
            echo "   ✅ Table: $t"
        else
            echo "   ❌ Table: $t MISSING"
            echo "      FIX: python3 scripts/init_db.py --verbose"
            ISSUES=$((ISSUES + 1))
        fi
    done

    MISSING_DREAM=0
    for t in nima_insights nima_patterns nima_dream_runs nima_suppressed_memories nima_pruner_runs nima_lucid_moments; do
        echo "$TABLES" | grep -q "$t" || MISSING_DREAM=$((MISSING_DREAM + 1))
    done
    if [ "$MISSING_DREAM" -gt 0 ]; then
        echo "   ⚠️  $MISSING_DREAM dream tables missing"
        echo "      FIX: python3 scripts/init_db.py --verbose"
        WARNINGS=$((WARNINGS + 1))
    else
        echo "   ✅ All 6 dream tables present"
    fi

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

    # Check SQLite schema columns (including delta_scorer requirements)
    python3 -c "
import sqlite3, sys
conn = sqlite3.connect('$SQLITE_DB')
cols = {c[1] for c in conn.execute('PRAGMA table_info(memory_nodes)').fetchall()}
ALL_REQUIRED = [
    'themes', 'recall_total', 'recall_successes', 'bayes_confidence',
    'is_ghost', 'strength', 'decay_rate', 'last_accessed', 'fe_score',
    'dismissal_count', 'affect_json', 'session_key', 'conversation_id',
    'turn_id', 'summary', 'who',
]
missing = [c for c in ALL_REQUIRED if c not in cols]
if missing:
    print(f'   ❌ SQLite schema drift — missing columns: {\", \".join(missing)}')
    print(f'      FIX: python3 scripts/init_db.py --verbose')
    sys.exit(1)
else:
    print(f'   ✅ SQLite schema: all {len(ALL_REQUIRED)} required columns present')
conn.close()
" 2>/dev/null || ISSUES=$((ISSUES + 1))
else
    echo "   ⚠️  SQLite not found — run init_db.py to create it"
    echo "      FIX: python3 scripts/init_db.py --verbose"
    WARNINGS=$((WARNINGS + 1))
fi

# Check nima.db exists and is readable
NIMA_DB="$NIMA_HOME/memory/nima.db"
if [ -f "$NIMA_DB" ]; then
    SIZE=$(du -h "$NIMA_DB" | cut -f1)
    echo "   ✅ nima.db: $NIMA_DB ($SIZE)"
elif [ -f "$SQLITE_DB" ]; then
    echo "   ℹ️  nima.db not found — using legacy graph.sqlite"
else
    echo "   ⚠️  No database found (nima.db or graph.sqlite)"
    echo "      FIX: python3 scripts/init_db.py --verbose"
    WARNINGS=$((WARNINGS + 1))
fi
echo ""

# ── Database Health & Enrichment ────────────────────────────────────────────
# Validates the protections installed by Tier A of the DB health plan
# (safety pragmas + integrity gate) and reports enrichment coverage on the
# columns that enrich_and_clean.py backfills. All checks are read-only.
echo "🩺 Database Health"
if [ -f "$NIMA_DB" ]; then
    HEALTH_JSON=$(NIMA_DB="$NIMA_DB" python3 - <<'PY' 2>&1
import json, os, sqlite3
db = os.environ["NIMA_DB"]
facts = {}
try:
    c = sqlite3.connect(db, timeout=5.0)
    row = c.execute("PRAGMA quick_check").fetchone()
    facts["integrity"] = row[0] if row else "empty"

    facts["journal_mode"] = (c.execute("PRAGMA journal_mode").fetchone() or ["?"])[0]
    facts["synchronous"]  = (c.execute("PRAGMA synchronous").fetchone()  or [None])[0]
    facts["busy_timeout"] = (c.execute("PRAGMA busy_timeout").fetchone() or [None])[0]
    facts["mmap_size"]    = (c.execute("PRAGMA mmap_size").fetchone()    or [None])[0]

    try:
        facts["orphan_memory_edges"] = c.execute(
            "SELECT COUNT(*) FROM memory_edges me "
            "LEFT JOIN memory_nodes ns ON ns.id = me.source_id "
            "LEFT JOIN memory_nodes nt ON nt.id = me.target_id "
            "WHERE ns.id IS NULL OR nt.id IS NULL"
        ).fetchone()[0]
    except Exception:
        facts["orphan_memory_edges"] = -1
    try:
        facts["orphan_hebbian_edges"] = c.execute(
            "SELECT COUNT(*) FROM hebbian_edges he "
            "LEFT JOIN memory_nodes na ON na.id = he.node_a "
            "LEFT JOIN memory_nodes nb ON nb.id = he.node_b "
            "WHERE na.id IS NULL OR nb.id IS NULL"
        ).fetchone()[0]
    except Exception:
        facts["orphan_hebbian_edges"] = -1

    total = c.execute("SELECT COUNT(*) FROM memory_nodes").fetchone()[0]
    facts["memory_nodes_total"] = total
    if total > 0:
        # Populated = any non-null, non-empty-string value. An empty
        # JSON array/object (`[]` / `{}`) means the enrichment worker
        # ran and produced a well-formed result with nothing to
        # record (e.g. a short memory with no NER entities, or a
        # neutral message with no detected affect) — that is not a
        # gap, so we count it as populated.
        for col in ("core_fact", "entities", "memory_type", "cortex", "affect_signal"):
            try:
                n = c.execute(
                    f"SELECT COUNT(*) FROM memory_nodes WHERE {col} IS NOT NULL AND {col} != ''"
                ).fetchone()[0]
                facts[f"coverage_{col}"] = int(100 * n / total)
            except Exception:
                facts[f"coverage_{col}"] = -1
    c.close()
except Exception as exc:
    facts["error"] = f"{type(exc).__name__}: {exc}"
print(json.dumps(facts))
PY
)
    FACT() { echo "$HEALTH_JSON" | python3 -c "import json,sys; d=json.loads(sys.stdin.read()); print(d.get('$1','?'))" 2>/dev/null; }

    ERR=$(FACT error)
    if [ -n "$ERR" ] && [ "$ERR" != "?" ]; then
        echo "   ❌ probe failed: $ERR"
        ISSUES=$((ISSUES + 1))
    else
        INTEGRITY=$(FACT integrity)
        if [ "$INTEGRITY" = "ok" ]; then
            echo "   ✅ integrity: ok"
        else
            echo "   ❌ integrity: $INTEGRITY"
            echo "      FIX: back up then repair:"
            echo "           python3 scripts/ops/backup_nima_db.py"
            echo "           python3 scripts/ops/repair_nima_db.py --dry-run"
            echo "           python3 scripts/ops/repair_nima_db.py --execute"
            echo "           (stop the API first; see docs/operations/db-health-runbook.md)"
            ISSUES=$((ISSUES + 1))
        fi

        JMODE=$(FACT journal_mode)
        SYNC=$(FACT synchronous)
        BUSY=$(FACT busy_timeout)
        MMAP=$(FACT mmap_size)
        echo "   ℹ️  pragmas: journal_mode=$JMODE synchronous=$SYNC busy_timeout=${BUSY}ms mmap_size=${MMAP}"
        if [ "$(echo "$JMODE" | tr '[:upper:]' '[:lower:]')" != "wal" ]; then
            echo "   ⚠️  journal_mode is not WAL — connections should apply apply_safety_pragmas()"
            WARNINGS=$((WARNINGS + 1))
        fi

        ORPHAN_ME=$(FACT orphan_memory_edges)
        ORPHAN_HE=$(FACT orphan_hebbian_edges)
        if [ "$ORPHAN_ME" = "0" ] && [ "$ORPHAN_HE" = "0" ]; then
            echo "   ✅ no orphan edges (memory_edges + hebbian_edges)"
        else
            echo "   ⚠️  orphan edges: memory_edges=$ORPHAN_ME hebbian_edges=$ORPHAN_HE"
            echo "      FIX: python3 scripts/ops/enrich_and_clean.py --phases 1,2 --execute"
            WARNINGS=$((WARNINGS + 1))
        fi

        TOTAL=$(FACT memory_nodes_total)
        echo "   ℹ️  memory_nodes: $TOTAL rows"
        for col in core_fact entities memory_type cortex affect_signal; do
            PCT=$(FACT coverage_$col)
            if [ "$PCT" = "?" ] || [ "$PCT" = "-1" ]; then
                echo "   ⚠️  $col coverage: unknown"
            elif [ "$PCT" -ge 95 ]; then
                echo "   ✅ $col coverage: ${PCT}%"
            elif [ "$PCT" -ge 80 ]; then
                echo "   ℹ️  $col coverage: ${PCT}%"
            else
                echo "   ⚠️  $col coverage: ${PCT}%  (run enrich_and_clean.py --execute)"
                WARNINGS=$((WARNINGS + 1))
            fi
        done
    fi
else
    echo "   ⚠️  (skipping — no nima.db)"
fi
echo ""

# ── Precog Database ──────────────────────────────────────────────────────────
echo "🔮 Precognitions"
# Precognitions table lives in the unified DB (nima.db), not a separate sqlite file.
NIMA_DB="$NIMA_HOME/memory/nima.db"
if [ -f "$NIMA_DB" ]; then
    python3 -c "
import sqlite3
conn = sqlite3.connect('$NIMA_DB')
try:
    cols = [r[1] for r in conn.execute('PRAGMA table_info(precognitions)').fetchall()]
    if not cols:
        print('   ⚠️  precognitions table not yet created (initializes on first mining cycle)')
    else:
        total = conn.execute('SELECT count(*) FROM precognitions').fetchone()[0]
        active = conn.execute(\"SELECT count(*) FROM precognitions WHERE status IN ('active','pending')\").fetchone()[0]
        schema = 'V2' if 'source_predictors' in cols else 'V1 (migration pending)'
        print(f'   ✅ precognitions ({schema}): {total} total, {active} active/pending')
except Exception as e:
    print(f'   ⚠️  Could not query precognitions: {e}')
conn.close()
" 2>/dev/null
else
    echo "   ⚠️  nima.db not found — run install.sh first"
fi

# Check precog prep cache
PREP_CACHE="$NIMA_HOME/precog_prep/latest.json"
if [ -f "$PREP_CACHE" ]; then
    python3 -c "
import json, time
with open('$PREP_CACHE') as f:
    p = json.load(f)
age_min = (int(time.time()) - p.get('timestamp', 0)) / 60
tier = p.get('winning_tier', '?')
model = p.get('recommended_model', '?').split('/')[-1]
cats = ','.join(p.get('categories', []))
if age_min > 240:
    print(f'   ⚠️  Prep cache stale ({age_min:.0f}m old, TTL=240m) — tier: {tier} → {model}')
else:
    print(f'   ✅ Prep cache fresh ({age_min:.0f}m old) — {cats} | {tier}→{model}')
" 2>/dev/null
else
    echo "   ⚠️  No precog prep cache found (cron hasn't run yet)"
fi
echo ""

# ── Hooks ────────────────────────────────────────────────────────────────────
echo "🔌 Hooks ($EXTENSIONS_DIR)"

# Check unified nima-openclaw-plugin
PLUGIN_DIR="$EXTENSIONS_DIR/nima-openclaw-plugin"
if [ -d "$PLUGIN_DIR" ]; then
    REQUIRED="index.js openclaw.plugin.json"
    ALL_PRESENT=true
    for f in $REQUIRED; do
        [ -f "$PLUGIN_DIR/$f" ] || ALL_PRESENT=false
    done
    $ALL_PRESENT && echo "   ✅ nima-openclaw-plugin" || { echo "   ⚠️  nima-openclaw-plugin — some files missing"; echo "      FIX: cp -r nima-openclaw-plugin $EXTENSIONS_DIR/"; WARNINGS=$((WARNINGS + 1)); }
else
    echo "   ❌ nima-openclaw-plugin — not installed"
    echo "      FIX: cp -r nima-openclaw-plugin $EXTENSIONS_DIR/"
    ISSUES=$((ISSUES + 1))
fi
echo ""

# ── OpenClaw Config ──────────────────────────────────────────────────────────
echo "⚙️  OpenClaw Config"
CONFIG="$HOME/.openclaw/openclaw.json"
if [ -f "$CONFIG" ]; then
    python3 -c "
import json
with open('$CONFIG') as f:
    cfg = json.load(f)
plugins = cfg.get('plugins', {}).get('entries', {})
for h in ['nima-openclaw-plugin']:
    if h in plugins:
        enabled = plugins[h].get('enabled', True)
        print(f'   {\"✅\" if enabled else \"⚠️  disabled\"} {h} in config')
    else:
        print(f'   ❌ {h} NOT in config')
        print(f'      FIX: Add to plugins.entries in openclaw.json')
" 2>/dev/null
else
    echo "   ❌ Config not found at $CONFIG"
    ISSUES=$((ISSUES + 1))
fi
echo ""

# ── Cron Jobs ────────────────────────────────────────────────────────────────
echo "⏰ Cron Jobs"

if [ -f "$CRON_FILE" ]; then
    CRON_ISSUES=$(python3 << PYEOF
import json, time, sys

cron_file = "$CRON_FILE"

# All cron jobs NIMA needs to run fully.
# Grouped by category — CRITICAL jobs cause ❌ if missing; RECOMMENDED cause ⚠️.
required = {
    # ── Memory lifecycle (CRITICAL) ──────────────────────────────────────────
    "nima-memory-pruner": {
        "desc": "prunes low-value memories to keep DB lean",
        "schedule": "0 2 * * *",
        "example": "daily at 2AM",
        "critical": True,
        "docs": "INSTALL.md → 'Cron Jobs' section",
    },
    "nima-dream-consolidation": {
        "desc": "dream-consolidates memories into insights/patterns",
        "schedule": "0 2 * * *",
        "example": "daily at 2AM",
        "critical": True,
        "docs": "INSTALL.md → 'Cron Jobs' section",
        "alt_names": ["NIMA Dream Consolidation", "nima-dream", "lilu_dream_consolidation", "dream_consolidation"],
    },
    "nima-embedding-index": {
        "desc": "rebuilds FAISS/embedding index for fast semantic search",
        "schedule": "0 3 * * *",
        "example": "daily at 3AM",
        "critical": True,
        "docs": "INSTALL.md → 'Cron Jobs' section",
    },

    # ── Precognition (CRITICAL) ──────────────────────────────────────────────
    "nima-precognition-miner": {
        "desc": "mines memory patterns → generates precognitions",
        "schedule": "0 6 * * *",
        "example": "daily at 6AM",
        "critical": True,
        "docs": "INSTALL.md → 'Precognitive Actions' section",
    },
    "nima-precognitive-actions": {
        "desc": "pre-warms context cache for session injection",
        "schedule": "0 */4 * * *",
        "example": "every 4 hours",
        "critical": True,
        "docs": "INSTALL.md → 'Precognitive Actions' section",
    },

    # ── Quality / scoring (RECOMMENDED) ─────────────────────────────────────
    "nima-delta-scorer": {
        "desc": "scores memory deltas for importance/novelty",
        "schedule": "30 3 * * *",
        "example": "daily at 3:30AM",
        "critical": False,
        "docs": "INSTALL.md → 'Cron Jobs' section",
    },
    "nima-deduplication": {
        "desc": "deduplicates and ghost-marks near-duplicate memories",
        "schedule": "0 4 * * 0",
        "example": "weekly on Sunday 4AM",
        "critical": False,
        "docs": "INSTALL.md → 'Cron Jobs' section",
    },

    # ── Lucid moments (RECOMMENDED) ─────────────────────────────────────────
    "lucid-memory-moments": {
        "desc": "spontaneous memory surfacing during active hours",
        "schedule": "0 10,14,18,20 * * *",
        "example": "4x/day at 10AM/2PM/6PM/8PM",
        "critical": False,
        "docs": "INSTALL.md → 'Cron Jobs' section",
    },
}

try:
    with open(cron_file) as f:
        data = json.load(f)
    jobs = data.get("jobs", [])
except Exception as e:
    print(f"   ⚠️  Could not read {cron_file}: {e}")
    print("CRON_ISSUE_COUNT=5")
    sys.exit(0)

# Build lookup by name (and alt_names)
job_lookup = {}
for j in jobs:
    name = j.get("name", "")
    job_lookup[name] = j
    # Also index by normalized lowercase
    job_lookup[name.lower()] = j

issues = 0

for name, cfg in required.items():
    # Try exact name, alt_names, and lowercase variants
    candidates = [name] + cfg.get("alt_names", [])
    job = None
    for c in candidates:
        job = job_lookup.get(c) or job_lookup.get(c.lower())
        if job:
            break

    critical = cfg["critical"]
    icon_missing = "❌" if critical else "⚠️ "

    if job:
        state = job.get("state", {})
        last_run_ms = state.get("lastRunAtMs", 0)
        last_status = state.get("lastRunStatus", "unknown")
        enabled = job.get("enabled", True)
        schedule = job.get("schedule", {})
        expr = schedule.get("expr", "?")

        if not enabled:
            print(f"   ⚠️  {name} — DISABLED (schedule: {expr})")
            print(f"      FIX: Set enabled=true in {cron_file}")
            if critical:
                issues += 1
            continue

        if last_run_ms:
            age_h = (time.time() - last_run_ms / 1000) / 3600
            status_icon = "✅" if last_status in ("ok", "success") else "⚠️ "
            print(f"   {status_icon} {name} — last run {age_h:.1f}h ago ({last_status}), schedule: {expr}")
        else:
            print(f"   ✅ {name} — configured (never run yet), schedule: {expr}")
    else:
        tag = "CRITICAL" if critical else "recommended"
        print(f"   {icon_missing} {name} — NOT CONFIGURED ({tag})")
        print(f"      Purpose: {cfg['desc']}")
        print(f"      Suggested schedule: {cfg['example']} ({cfg['schedule']})")
        print(f"      FIX: See {cfg['docs']}")
        if critical:
            issues += 1

if issues == 0:
    print("   ✅ All critical cron jobs are configured")
print(f"CRON_ISSUE_COUNT={issues}")
PYEOF
)
    echo "$CRON_ISSUES" | grep -v 'CRON_ISSUE_COUNT='
    CRON_COUNT=$(echo "$CRON_ISSUES" | grep -o 'CRON_ISSUE_COUNT=[0-9]*' | cut -d= -f2)
    if [ -n "$CRON_COUNT" ] && [ "$CRON_COUNT" -gt 0 ] 2>/dev/null; then
        ISSUES=$((ISSUES + CRON_COUNT))
    fi

else
    echo "   ⚠️  Cron file not found at $CRON_FILE"
    echo "      (OpenClaw gateway may not have been started yet)"
    echo "   Required jobs (5 critical + 3 recommended):"
    echo "   ❌ nima-memory-pruner, nima-dream-consolidation, nima-embedding-index"
    echo "   ❌ nima-precognition-miner, nima-precognitive-actions"
    echo "   ⚠️  nima-delta-scorer, nima-deduplication, lucid-memory-moments"
    WARNINGS=$((WARNINGS + 1))
fi
echo ""

# ── Environment Variables ─────────────────────────────────────────────────────
echo "🌍 Environment"

# NIMA_HOME
if [ -n "$NIMA_HOME" ] && [ -d "$NIMA_HOME" ]; then
    echo "   ✅ NIMA_HOME=$NIMA_HOME"
else
    echo "   ⚠️  NIMA_HOME not set or directory missing (defaults to ~/.nima)"
    echo "      FIX: Set NIMA_HOME in ~/.nima/.env or openclaw.json env section"
    WARNINGS=$((WARNINGS + 1))
fi

# NIMA_DB_BACKEND
DB_BACKEND="${NIMA_DB_BACKEND:-sqlite}"
if [ "$DB_BACKEND" = "sqlite" ]; then
    echo "   ✅ NIMA_DB_BACKEND=sqlite"
else
    echo "   ❌ NIMA_DB_BACKEND=$DB_BACKEND (invalid — use 'sqlite')"
    ISSUES=$((ISSUES + 1))
fi

# Check for old/conflicting env vars
python3 -c "
import os
old_vars = {
    'NIMA_LADYBUG_ENABLED': 'removed — LadybugDB is no longer supported',
    'NIMA_STORE':           'use NIMA_DB_BACKEND instead',
    'NIMA_LLM_BASE':        'use NIMA_LLM_BASE_URL instead (missing _URL suffix)',
    'NIMA_LLM_KEY':         'use NIMA_LLM_API_KEY instead',
}
found = []
for var, note in old_vars.items():
    if os.environ.get(var):
        found.append((var, note))
if found:
    for var, note in found:
        print(f'   ⚠️  {var} is set but deprecated — {note}')
        print(f'      FIX: Remove {var} from ~/.nima/.env and openclaw.json env')
else:
    print('   ✅ No deprecated env vars found')
" 2>/dev/null

# NIMA_BOT_NAME / NIMA_IDENTITY_NAME
[ -n "$NIMA_BOT_NAME" ] && echo "   ✅ NIMA_BOT_NAME=$NIMA_BOT_NAME" || { echo "   ⚠️  NIMA_BOT_NAME not set — affect identity may show as 'agent'"; echo "      FIX: Set NIMA_BOT_NAME=<botname> in openclaw.json env"; WARNINGS=$((WARNINGS + 1)); }
[ -n "$NIMA_IDENTITY_NAME" ] && echo "   ✅ NIMA_IDENTITY_NAME=$NIMA_IDENTITY_NAME" || echo "   ⚠️  NIMA_IDENTITY_NAME not set (falls back to NIMA_BOT_NAME)"
echo ""

# ── Feature Flags ─────────────────────────────────────────────────────────────
echo "⚙️  Feature Flags"
python3 -c "
import os, sys

flags = [
    # (var, default_on, expected_on_value, critical, desc)
    ('NER_ENABLED',                True,  '1',    True,  'NER entity extraction — memory graph enrichment'),
    ('NIMA_NER_BACKFILL_ENABLED',  True,  '1',    True,  'NER backfill worker — enriches historical memories'),
    ('NIMA_ENRICHMENT_WORKER_ENABLED', True, '1', True,  'Background enrichment worker'),
    ('AFFECT_MODULATION_ENABLED',  True,  'true', True,  'Affect tone modulation in responses'),
    ('SOMNI_ENABLED',              True,  '1',    True,  'SOMNI dream consolidation engine'),
    ('NIMA_EMBEDDING_CACHE',       True,  '1',    True,  'Embedding cache in retriever'),
]

issues = 0
for var, default_on, expected_on, critical, desc in flags:
    raw = os.environ.get(var)
    if raw is None:
        # var not set — use the compiled-in default
        enabled = default_on
        source = '(default)'
    else:
        enabled = raw.strip().lower() in {'1', 'true', 'yes', 'on'}
        source = f'={raw.strip()}'
    if enabled:
        print(f'   ✅ {var}{source}  ({desc})')
    else:
        icon = '❌' if critical else '⚠️ '
        print(f'   {icon} {var} is OFF — {desc}')
        print(f'      FIX: Add {var}={expected_on} to ~/.nima/.env')
        if critical:
            issues += 1

sys.exit(issues)
" 2>/dev/null
ISSUES=$((ISSUES + $?))
echo ""

# ── LLM Configuration ────────────────────────────────────────────────────────
echo "🤖 LLM (Precognition)"
python3 -c "
import os, urllib.request, json, sys

provider  = os.environ.get('NIMA_LLM_PROVIDER', '')
api_key   = os.environ.get('NIMA_LLM_API_KEY', '') or os.environ.get('OPENAI_API_KEY', '')
base_url  = os.environ.get('NIMA_LLM_BASE_URL', 'https://api.openai.com/v1')
model     = os.environ.get('NIMA_LLM_MODEL', 'gpt-4o-mini')

if not api_key:
    print('   ❌ No LLM API key found (NIMA_LLM_API_KEY or OPENAI_API_KEY)')
    print('      Precognition mining will fail silently without an LLM key.')
    print('      FIX: Set NIMA_LLM_API_KEY in openclaw.json env section')
    print('           and NIMA_LLM_BASE_URL / NIMA_LLM_MODEL for non-OpenAI providers')
    sys.exit(1)

print(f'   ✅ NIMA_LLM_API_KEY: set ({len(api_key)} chars)')
print(f'   ✅ NIMA_LLM_BASE_URL: {base_url}')
print(f'   ✅ NIMA_LLM_MODEL: {model}')

# Detect provider from base_url and validate key format matches
KNOWN_PROVIDERS = {
    'api.openai.com':        {'name': 'OpenAI',       'key_prefix': 'sk-',      'note': None},
    'api.anthropic.com':     {'name': 'Anthropic',    'key_prefix': 'sk-ant-',  'note': None},
    'api.minimax.io':        {'name': 'MiniMax',      'key_prefix': 'sk-cp-',   'note': None},
    'api.groq.com':          {'name': 'Groq',         'key_prefix': 'gsk_',     'note': None},
    'api.together.xyz':      {'name': 'Together',     'key_prefix': 'tog-',     'note': None},
    'openrouter.ai':         {'name': 'OpenRouter',   'key_prefix': 'sk-or-',   'note': None},
    'api.deepseek.com':      {'name': 'DeepSeek',     'key_prefix': 'sk-',      'note': None},
    'api.mistral.ai':        {'name': 'Mistral',      'key_prefix': None,       'note': None},
    'generativelanguage.google': {'name': 'Gemini',   'key_prefix': 'AI',       'note': None},
    'localhost':             {'name': 'local/Ollama', 'key_prefix': None,       'note': 'local endpoint — no key needed'},
    '127.0.0.1':             {'name': 'local/Ollama', 'key_prefix': None,       'note': 'local endpoint — no key needed'},
    'litellm':               {'name': 'LiteLLM',      'key_prefix': None,       'note': 'proxy — key format varies'},
}

detected = None
for host, info in KNOWN_PROVIDERS.items():
    if host in base_url:
        detected = info
        break

if detected:
    name = detected['name']
    prefix = detected['key_prefix']
    note = detected.get('note')
    if note:
        print(f'   ✅ Provider detected: {name} ({note})')
    elif prefix and not api_key.startswith(prefix):
        print(f'   ⚠️  Provider looks like {name} (base_url: {base_url})')
        print(f'      but key does not start with expected prefix \"{prefix}\"')
        print(f'      This may cause auth failures — verify NIMA_LLM_API_KEY and NIMA_LLM_BASE_URL match')
    else:
        print(f'   ✅ Provider detected: {name} — key format looks correct')
elif 'api.openai.com' not in base_url:
    # Unknown provider — just confirm user has set a custom base
    print(f'   ✅ Custom LLM endpoint: {base_url}')
else:
    # Default OpenAI endpoint
    if not api_key.startswith('sk-'):
        print(f'   ⚠️  Using OpenAI endpoint but key format is unexpected (does not start with sk-)')
        print(f'      FIX: Verify NIMA_LLM_BASE_URL matches your provider')
" 2>/dev/null || ISSUES=$((ISSUES + 1))
echo ""

# ── Cron Job Quality ─────────────────────────────────────────────────────────
echo "🔕 Cron Silence Gates"
if [ -f "$CRON_FILE" ]; then
    python3 -c "
import json

with open('$CRON_FILE') as f:
    d = json.load(f)
jobs = d.get('jobs', [])

SIGNAL_JOBS = ['precognition-miner', 'precognitive-actions', 'lucid-memory-moments', 'lucid-moments']
issues = 0
ok = 0
for j in jobs:
    jid = j.get('id','')
    name = j.get('name','').lower()
    msg  = j.get('payload',{}).get('message','') or j.get('payload',{}).get('text','')
    if any(k in jid.lower() or k in name for k in SIGNAL_JOBS):
        if 'no_signal' in msg or 'NOTHING' in msg or 'output nothing' in msg.lower():
            ok += 1
        else:
            print(f'   ⚠️  {jid} — missing silence gate (will report even when no data)')
            print(f'      FIX: Add to message: \"If output contains no_signal, output NOTHING and stop.\"')
            issues += 1

if issues == 0 and ok > 0:
    print(f'   ✅ All {ok} signal-gated cron jobs have silence gates')
elif issues == 0 and ok == 0:
    print('   ✅ No signal-gated jobs found')
" 2>/dev/null
else
    echo "   ℹ️  No cron file found — skipping silence gate check"
fi
echo ""

# ── Embedding Provider ───────────────────────────────────────────────────────
echo "🔤 Embeddings"
EMBEDDER="${NIMA_EMBEDDER:-local}"
echo "   Provider: $EMBEDDER"
case $EMBEDDER in
    voyage)
        [ -n "$VOYAGE_API_KEY" ] && echo "   ✅ VOYAGE_API_KEY is set" || { echo "   ❌ VOYAGE_API_KEY not set"; echo "      FIX: export VOYAGE_API_KEY=your-voyage-api-key"; ISSUES=$((ISSUES + 1)); }
        ;;
    openai)
        [ -n "$OPENAI_API_KEY" ] && echo "   ✅ OPENAI_API_KEY is set" || { echo "   ❌ OPENAI_API_KEY not set"; ISSUES=$((ISSUES + 1)); }
        ;;
    local)
        echo "   ✅ Using local embeddings (no API key needed)"
        ;;
    ollama)
        echo "   ✅ Using Ollama (${NIMA_OLLAMA_MODEL:-nomic-embed-text})"
        ;;
esac
echo ""

# ── Python Package Dependencies ──────────────────────────────────────────────
echo "📦 Python Package Dependencies (for cron jobs)"
NIMA_EMBEDDER_PROVIDER="$EMBEDDER" python3 -c "
import importlib, os, sys

embedder = os.environ.get('NIMA_EMBEDDER_PROVIDER', 'local')

packages = [
    ('voyageai', 'voyageai not installed — embedding backfill will fail', 'pip install voyageai', embedder == 'voyage'),
    ('faiss', 'faiss-cpu not installed — semantic search uses brute force (slow)', 'pip install faiss-cpu', False),
    ('sqlean', 'sqlean not installed — enhanced SQLite functions unavailable', 'pip install sqlean.py', False),
    ('sqlite_vec', 'sqlite_vec not installed — native vector search unavailable', 'pip install sqlite-vec', False),
    ('sqlite_rembed', 'sqlite-rembed not installed — local embedding pipeline unavailable', 'pip install sqlite-rembed', False),
]

critical_issues = 0
for pkg, warn_msg, fix_cmd, critical in packages:
    try:
        importlib.import_module(pkg)
        print(f'   ✅ {pkg}')
    except ImportError:
        icon = '❌' if critical else '⚠️ '
        print(f'   {icon} {warn_msg}')
        print(f'      FIX: {fix_cmd}')
        if critical:
            critical_issues += 1

sys.exit(critical_issues)
" 2>/dev/null
PKG_ISSUES=$?
ISSUES=$((ISSUES + PKG_ISSUES))
echo ""

# ── Hook ESM Validation ──────────────────────────────────────────────────────
echo "🧩 Hook ESM Validation"
python3 << 'PYEOF'
import json, os, sys, re
from pathlib import Path

repo_root = Path.cwd()
plugin_dir = repo_root / 'nima-openclaw-plugin'
issues = 0

if not plugin_dir.exists():
    print("   ℹ️  nima-openclaw-plugin not found — skipping")
else:
    pkg_json = plugin_dir / 'package.json'
    if not pkg_json.exists():
        print("   ℹ️  nima-openclaw-plugin has no package.json — skipping")
    else:
        try:
            pkg = json.loads(pkg_json.read_text())
        except Exception as e:
            print(f"   ❌ nima-openclaw-plugin — invalid package.json: {e}")
            issues += 1
        else:
            if pkg.get('type') == 'module':
                for js_file in plugin_dir.glob('*.js'):
                    try:
                        content = js_file.read_text()
                    except Exception as e:
                        print(f"   ❌ nima-openclaw-plugin — cannot read {js_file.name}: {e}")
                        issues += 1
                        continue

                    if re.search(r'\brequire\s*\(', content):
                        print(f"   ❌ nima-openclaw-plugin — CommonJS require() found in ESM file: {js_file.name}")
                        print("      FIX: use node: imports or dynamic import()")
                        issues += 1

                    if '__dirname' in content and 'const __dirname = dirname(__filename);' not in content:
                        print(f"   ❌ nima-openclaw-plugin — __dirname used without ESM polyfill: {js_file.name}")
                        print("      FIX: define __filename/fileURLToPath(import.meta.url) and __dirname")
                        issues += 1

if issues == 0:
    print("   ✅ No require() usage found in ESM hook files")
else:
    print(f"   Found {issues} ESM/CJS compatibility issue(s)")
PYEOF
echo ""

# ── Cron Command Validation ──────────────────────────────────────────────────
echo "🔍 Cron Command Validation"
python3 << 'PYEOF'
import json, sys, os, re
import subprocess

cron_file = os.path.expanduser("~/.openclaw/cron/jobs.json")
if not os.path.exists(cron_file):
    print("   ℹ️  No cron file found — skipping validation")
    sys.exit(0)

with open(cron_file) as f:
    data = json.load(f)
jobs = data.get("jobs", [])

issues = 0
for job in jobs:
    if not job.get("enabled", True):
        continue
    msg = job.get("payload", {}).get("message", "")
    if not msg:
        continue
    
    # Look for "python3 -m nima_core.X" or "-m nima_core.X" patterns
    # Module names are alphanumeric with underscores, stop at non-word chars
    matches = re.findall(r'(?:python3\s+-m|\.venv/bin/python\d*\s+-m|/[^\s]*/python\d*\s+-m)\s+([\w]+(?:\.[\w]+)*)', msg)
    for module in matches:
        # Check if module exists in nima_core
        # Try system python first, then venv paths mentioned in the message
        python_paths = ["python3"]
        # Match full path to Python: /Users/.../venv/bin/python3 or /home/.../.venv/bin/python3
        venv_match = re.search(r'(/[^\s]*(?:\.venv|venv)/bin/python\d*)', msg)
        if venv_match:
            venv_path = venv_match.group(1)
            python_paths.insert(0, venv_path)
        
        found = False
        for py_path in python_paths:
            try:
                result = subprocess.run(
                    [py_path, "-c", f"import {module}"],
                    capture_output=True,
                    timeout=5
                )
                if result.returncode == 0:
                    found = True
                    break
            except Exception:
                continue
        
        if not found:
            print(f"   ❌ {job.get('name', job.get('id', '?'))}")
            print(f"      Module '{module}' not found in Python path")
            print(f"      Command: {msg[:80]}...")
            print(f"      FIX: Check module name or install nima_core properly")
            issues += 1

if issues == 0:
    print("   ✅ All cron job Python modules found")
else:
    print(f"   Found {issues} issue(s) with cron commands")
PYEOF
echo ""

# ── Auto-Migration Check ─────────────────────────────────────────────────────
echo "🔄 Schema Migration Check"
python3 << 'PYEOF'
import sqlite3, os, sys

NIMA_HOME = os.path.expanduser(os.environ.get('NIMA_HOME', '~/.nima'))
sqlite_db = os.path.join(NIMA_HOME, 'memory', 'graph.sqlite')

if not os.path.exists(sqlite_db):
    print("   ℹ️  SQLite DB not found — skipping migration check")
    sys.exit(0)

try:
    conn = sqlite3.connect(sqlite_db)
    cursor = conn.execute("PRAGMA table_info(memory_nodes)")
    existing_cols = {row[1] for row in cursor.fetchall()}
    conn.close()
    
    required_cols = [
        'recall_total', 'recall_successes', 'bayes_confidence',
        'is_ghost', 'strength', 'decay_rate', 'last_accessed', 
        'fe_score', 'themes', 'affect_json', 'session_key'
    ]
    
    missing = [c for c in required_cols if c not in existing_cols]
    
    if missing:
        print(f"   ⚠️  Schema drift detected — missing columns: {', '.join(missing)}")
        print(f"      FIX: python3 scripts/init_db.py --verbose")
        print(f"      (This will auto-migrate existing databases)")
        sys.exit(1)
    else:
        print("   ✅ SQLite schema up to date")
        sys.exit(0)
except Exception as e:
    print(f"   ⚠️  Could not check schema: {e}")
    sys.exit(0)
PYEOF
if [ $? -ne 0 ]; then
    WARNINGS=$((WARNINGS + 1))
fi
echo ""

# ── Summary ──────────────────────────────────────────────────────────────────
echo "════════════════════════════════════════════════"
if [ "$ISSUES" -eq 0 ] && [ "$WARNINGS" -eq 0 ]; then
    echo "✅ All checks passed! NIMA is healthy."
elif [ "$ISSUES" -eq 0 ]; then
    echo "⚠️  $WARNINGS warning(s) found. Review above for details."
else
    echo "❌ $ISSUES issue(s), $WARNINGS warning(s) found. See FIX instructions above."
fi
echo ""
echo "Need help? https://github.com/lilubot/nima-core/issues"
