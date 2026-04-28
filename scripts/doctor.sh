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
_DOC_ENV="$NIMA_HOME/.env"

# Safe env var reader — parses .env with grep/cut instead of sourcing it.
# Sourcing executes arbitrary shell code; this is read-only and safe.
_read_env_doc() {
    local key="$1"
    [ -f "$_DOC_ENV" ] || { echo ""; return; }
    grep -E "^${key}=" "$_DOC_ENV" 2>/dev/null | tail -1 | cut -d= -f2- | sed "s/^['\"]//;s/['\"]$//"
}

# Load vars used in bash sections from .env (env overrides take precedence)
NIMA_EMBEDDER="${NIMA_EMBEDDER:-$(_read_env_doc "NIMA_EMBEDDER")}"
NIMA_AFFECT_MODEL="${NIMA_AFFECT_MODEL:-$(_read_env_doc "NIMA_AFFECT_MODEL")}"
NIMA_OLLAMA_BASE_URL="${NIMA_OLLAMA_BASE_URL:-$(_read_env_doc "NIMA_OLLAMA_BASE_URL")}"
NIMA_OLLAMA_MODEL="${NIMA_OLLAMA_MODEL:-$(_read_env_doc "NIMA_OLLAMA_MODEL")}"
NIMA_FEDERATION_ROLE="${NIMA_FEDERATION_ROLE:-$(_read_env_doc "NIMA_FEDERATION_ROLE")}"
NIMA_FEDERATION_HUB_URL="${NIMA_FEDERATION_HUB_URL:-$(_read_env_doc "NIMA_FEDERATION_HUB_URL")}"
NIMA_FEDERATION_NODE_ID="${NIMA_FEDERATION_NODE_ID:-$(_read_env_doc "NIMA_FEDERATION_NODE_ID")}"
NIMA_FEDERATION_KEY_PATH="${NIMA_FEDERATION_KEY_PATH:-$(_read_env_doc "NIMA_FEDERATION_KEY_PATH")}"
NIMA_FEDERATION_ADMIN_NODE_ID="${NIMA_FEDERATION_ADMIN_NODE_ID:-$(_read_env_doc "NIMA_FEDERATION_ADMIN_NODE_ID")}"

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

SQLITE_DB="${NIMA_DB_PATH:-$HOME/.nima/memory/nima.db}"
if [ -f "$SQLITE_DB" ]; then
    SIZE=$(du -h "$SQLITE_DB" | cut -f1)
    echo "   ✅ nima.db: $SQLITE_DB ($SIZE)"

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

    # Check ner_extraction_log columns (added via _ensure_column in memory_graph.py)
    python3 -c "
import sqlite3, sys
conn = sqlite3.connect('$SQLITE_DB')
tables = {r[0] for r in conn.execute(\"SELECT name FROM sqlite_master WHERE type='table'\").fetchall()}
if 'ner_extraction_log' not in tables:
    print('   ℹ️  ner_extraction_log not yet created (initializes on first NER run)')
else:
    cols = {c[1] for c in conn.execute('PRAGMA table_info(ner_extraction_log)').fetchall()}
    REQUIRED = [
        'memory_id', 'text_hash', 'entities_found', 'relations_found',
        'model_used', 'latency_ms', 'timestamp', 'attempted_at',
        'status', 'error', 'entities_added', 'relations_added',
    ]
    missing = [c for c in REQUIRED if c not in cols]
    if missing:
        print(f'   ❌ ner_extraction_log schema drift — missing columns: {\", \".join(missing)}')
        print(f'      FIX: restart the NIMA API server (triggers _ensure_column migrations)')
        print(f'      OR run: python3 scripts/ops/repair_ner_log.py')
        sys.exit(1)
    else:
        print(f'   ✅ ner_extraction_log schema: all {len(REQUIRED)} columns present')
conn.close()
" 2>/dev/null || ISSUES=$((ISSUES + 1))
else
    echo "   ✗ nima.db not found at $SQLITE_DB — run: python3 scripts/ops/run_nima_migrations.py"
    echo "      FIX: python3 scripts/init_db.py --verbose"
    WARNINGS=$((WARNINGS + 1))
fi

# Legacy graph.sqlite check — only warn if the file still exists (pre-migration installs)
if [ -f "$HOME/.nima/memory/graph.sqlite" ]; then
    echo "   ⚠️  Legacy graph.sqlite found. Run migration 007: python scripts/ops/run_nima_migrations.py"
fi

# Check nima.db alias (NIMA_DB used by health checks below)
NIMA_DB="$SQLITE_DB"

echo "   Checking pending migrations..."
python3 scripts/ops/run_nima_migrations.py --dry-run 2>&1 | grep -E "pending|applied|skipped" || true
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

# ── Schema Validation ─────────────────────────────────────────────────────────
echo "📋 Schema Validation (nima.db)"
if [ -f "$NIMA_DB" ]; then
    python3 - "$NIMA_DB" <<'PY'
import sqlite3, sys

db = sys.argv[1]
c = sqlite3.connect(db, timeout=5.0)
existing = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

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
        print(f"   ❌ Missing {group} tables: {', '.join(missing)}")
        any_missing = True
    else:
        print(f"   ✅ {group}: all {len(tables)} tables present")

if any_missing:
    print("")
    print("   FIX: python3 scripts/init_db.py --verbose")
    print("   (safe to run on existing database — uses CREATE TABLE IF NOT EXISTS)")

if "memory_nodes" in existing:
    cols = {r[1] for r in c.execute("PRAGMA table_info(memory_nodes)").fetchall()}
    missing_cols = [col for col in REQUIRED_COLS if col not in cols]
    if missing_cols:
        print(f"   ❌ memory_nodes missing columns: {', '.join(missing_cols)}")
        print("")
        print("   FIX: python3 scripts/init_db.py --verbose")
        print("   (safe to run on existing database — uses CREATE TABLE IF NOT EXISTS)")
        any_missing = True
    else:
        print(f"   ✅ memory_nodes schema: all {len(REQUIRED_COLS)} required columns present")

c.close()
if any_missing:
    sys.exit(1)
PY
    [ $? -ne 0 ] && ISSUES=$((ISSUES + 1))

    if python3 - "$NIMA_DB" <<'PY' 2>/dev/null; then
import sqlite3, sys
db = sys.argv[1]
c = sqlite3.connect(db, timeout=5.0)
tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
if "memory_nodes" not in tables:
    sys.exit(0)
cols = {r[1] for r in c.execute("PRAGMA table_info(memory_nodes)").fetchall()}
c.close()
sys.exit(0 if "ner_status" in cols else 1)
PY
        python3 - "$NIMA_DB" <<'PY'
import sqlite3, sys

db = sys.argv[1]
c = sqlite3.connect(db, timeout=5.0)
total = c.execute("SELECT count(*) FROM memory_nodes").fetchone()[0]

# NER backfill
pending = c.execute("SELECT count(*) FROM memory_nodes WHERE ner_status IS NULL OR ner_status='pending'").fetchone()[0]
if total > 0:
    pct = int(pending * 100 / total)
else:
    pct = 0

if pending == 0:
    print(f"   ✅ NER backfill: all {total} memories processed")
elif pct > 50:
    print(f"   ⚠️  NER backfill: {pending}/{total} memories pending ({pct}%) — FIX: python3 scripts/simple_ner_backfill.py")
    import os; open("/tmp/_nima_ner_warn", "w").close()
else:
    print(f"   ℹ️  NER backfill: {pending}/{total} memories still pending — RUN: python3 scripts/simple_ner_backfill.py")

# Embedding gaps
missing_emb = c.execute("SELECT count(*) FROM memory_nodes WHERE embedding IS NULL").fetchone()[0]
if missing_emb > 0:
    print(f"   ⚠️  {missing_emb}/{total} memories missing embeddings — FIX: python3 scripts/backfill_embeddings.py")
    open("/tmp/_nima_emb_warn", "w").close()
else:
    print(f"   ✅ all {total} memories have embeddings")

c.close()
PY
        # Count warnings from backfill checks
        [ -f /tmp/_nima_ner_warn ] && WARNINGS=$((WARNINGS + 1)) && rm -f /tmp/_nima_ner_warn
        [ -f /tmp/_nima_emb_warn ] && WARNINGS=$((WARNINGS + 1)) && rm -f /tmp/_nima_emb_warn
    fi
else
    echo "   ⚠️  (skipping — no nima.db found)"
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
import json, os, sys, time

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

# ── agentId vs NIMA_BOT_NAME sanity check ─────────────────────────
# A cron job's `agentId` determines the session key at spawn time.
# A bare "main" agentId produces session keys like
# `agent:main:telegram:direct:<id>` which collide across bots on the
# same gateway — a known footgun that caused production incidents
# where the wrong bot picked up another bot's cron work. Flag here
# so doctor surfaces the mismatch and operators can repair.
_bot_name = os.environ.get("NIMA_BOT_NAME", "").strip()
if _bot_name and _bot_name != "main":
    mismatched = [
        j.get("name", j.get("id", "<unnamed>"))
        for j in jobs
        if j.get("agentId") == "main"
    ]
    if mismatched:
        print(f"   ⚠️  {len(mismatched)} cron job(s) have agentId=\"main\" but")
        print(f"      NIMA_BOT_NAME={_bot_name}. Session keys will be")
        print(f"      `agent:main:...` instead of `agent:{_bot_name}:...`,")
        print(f"      which can collide across bots on the same gateway.")
        for n in mismatched[:5]:
            print(f"        • {n}")
        if len(mismatched) > 5:
            print(f"        ... and {len(mismatched) - 5} more")
        print(f"      FIX: edit {cron_file} — set each agentId to \"{_bot_name}\"")
        print(f"           or re-run ./install.sh (wizard now uses NIMA_BOT_NAME)")
        issues += 1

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
        print(f"      FIX: ./install.sh  (wizard will offer to install missing cron jobs)")
        print(f"           Or see {cfg['docs']} to add manually")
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
    echo "   FIX: ./install.sh  (wizard will offer to install missing cron jobs)"
    echo "        Or see INSTALL.md → 'Cron Jobs' section to add manually"
    WARNINGS=$((WARNINGS + 1))
fi

# Offer to install missing cron jobs if doctor is run interactively
if [ -t 0 ] && [ "${CRON_COUNT:-0}" -gt 0 ] 2>/dev/null; then
    echo ""
    printf "   Run ./install.sh now to set up missing cron jobs? [y/N]: "
    read -r _INSTALL_NOW
    if [ "$_INSTALL_NOW" = "y" ] || [ "$_INSTALL_NOW" = "Y" ]; then
        INSTALL_SH="$(dirname "$0")/../install.sh"
        [ -f "$INSTALL_SH" ] && bash "$INSTALL_SH" || echo "   ⚠️  install.sh not found — run it manually from the nima-core directory"
    fi
fi
echo ""

# ── Environment Variables ─────────────────────────────────────────────────────
echo "🌍 Environment"

# NIMA_HOME
if [ -n "$NIMA_HOME" ] && [ -d "$NIMA_HOME" ]; then
    echo "   ✅ NIMA_HOME=$NIMA_HOME"
else
    echo "   ⚠️  NIMA_HOME not set or directory missing (defaults to ~/.nima)"
    echo "      FIX: Add NIMA_HOME=~/.nima to ~/.nima/.env"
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
    'NIMA_DB':              'use NIMA_DB_PATH instead',
    'NIMA_SQLITE_DB':       'use NIMA_DB_PATH instead',
    'LILU_WORKSPACE':       'use OPENCLAW_WORKSPACE instead',
}
found = []
for var, note in old_vars.items():
    if os.environ.get(var):
        found.append((var, note))
if found:
    for var, note in found:
        print(f'   ⚠️  {var} is set but deprecated — {note}')
        print(f'      FIX: Remove {var} from ~/.nima/.env')
else:
    print('   ✅ No deprecated env vars found')
" 2>/dev/null

# NIMA_BOT_NAME / NIMA_IDENTITY_NAME
[ -n "$NIMA_BOT_NAME" ] && echo "   ✅ NIMA_BOT_NAME=$NIMA_BOT_NAME" || { echo "   ⚠️  NIMA_BOT_NAME not set — affect identity may show as 'agent'"; echo "      FIX: Add NIMA_BOT_NAME=<botname> to ~/.nima/.env"; WARNINGS=$((WARNINGS + 1)); }
[ -n "$NIMA_IDENTITY_NAME" ] && echo "   ✅ NIMA_IDENTITY_NAME=$NIMA_IDENTITY_NAME" || echo "   ⚠️  NIMA_IDENTITY_NAME not set (falls back to NIMA_BOT_NAME)"
echo ""

# ── Security ──────────────────────────────────────────────────────────────────
echo "🔐 Security"
_HMAC="${NIMA_HMAC_KEY:-}"
if [ -n "$_HMAC" ]; then
    echo "   ✅ NIMA_HMAC_KEY: set (${#_HMAC} chars)"
else
    echo "   ⚠️  NIMA_HMAC_KEY not set — federation auth and signed payloads will not work"
    echo "      FIX: openssl rand -hex 32  → add NIMA_HMAC_KEY=<value> to ~/.nima/.env"
    WARNINGS=$((WARNINGS + 1))
fi
_SK="${OPENCLAW_SESSION_KEY:-}"
if [ -n "$_SK" ] && [ "$_SK" != "cron" ] && [ "$_SK" != "change_me_random_secret" ]; then
    echo "   ✅ OPENCLAW_SESSION_KEY: set (${#_SK} chars)"
else
    echo "   ⚠️  OPENCLAW_SESSION_KEY is missing or still at placeholder value"
    echo "      FIX: openssl rand -hex 32  → add OPENCLAW_SESSION_KEY=<value> to ~/.nima/.env"
    WARNINGS=$((WARNINGS + 1))
fi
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
echo "🤖 LLM (Precognition & Enrichment)"
python3 -c "
import os, sys

provider  = os.environ.get('NIMA_LLM_PROVIDER', '')
api_key   = os.environ.get('NIMA_LLM_API_KEY', '') or os.environ.get('OPENAI_API_KEY', '')
base_url  = os.environ.get('NIMA_LLM_BASE_URL', '')
model     = os.environ.get('NIMA_LLM_MODEL', '')
distill   = os.environ.get('NIMA_DISTILL_MODEL', '')

if not api_key:
    print('   ❌ No LLM API key found (NIMA_LLM_API_KEY or OPENAI_API_KEY)')
    print('      Precognition mining and enrichment will fail without an LLM key.')
    print('      FIX: Add NIMA_LLM_API_KEY=<key> to ~/.nima/.env')
    print('           Add NIMA_LLM_BASE_URL and NIMA_LLM_MODEL for non-OpenAI providers')
    sys.exit(1)

print(f'   ✅ NIMA_LLM_API_KEY: set ({len(api_key)} chars)')
if base_url:
    print(f'   ✅ NIMA_LLM_BASE_URL: {base_url}')
else:
    print('   ⚠️  NIMA_LLM_BASE_URL not set — defaulting to https://api.openai.com/v1')
    print('      FIX: Add NIMA_LLM_BASE_URL to ~/.nima/.env if using a non-OpenAI provider')
if model:
    print(f'   ✅ NIMA_LLM_MODEL: {model}')
else:
    print('   ⚠️  NIMA_LLM_MODEL not set — will use provider default')
    print('      FIX: Add NIMA_LLM_MODEL=<your-model> to ~/.nima/.env (e.g. gpt-4o-mini, claude-haiku-4-5-20251001, llama3.2)')

if distill:
    print(f'   ✅ NIMA_DISTILL_MODEL: {distill}  (separate summarization model)')
else:
    print(f'   ℹ️  NIMA_DISTILL_MODEL not set — summarization uses NIMA_LLM_MODEL')

# Detect provider from base_url and validate key format
# Provider-to-default-URL mapping for detection when base_url is unset
PROVIDER_DEFAULTS = {
    'openai': 'https://api.openai.com/v1',
    'anthropic': 'https://api.anthropic.com',
}
effective_base = base_url or PROVIDER_DEFAULTS.get(provider, 'https://api.openai.com/v1')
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
    if host in effective_base:
        detected = info
        break

if detected:
    name = detected['name']
    prefix = detected['key_prefix']
    note = detected.get('note')
    if note:
        print(f'   ✅ Provider detected: {name} ({note})')
    elif prefix and not api_key.startswith(prefix):
        print(f'   ⚠️  Provider looks like {name} (base_url: {effective_base})')
        print(f'      but key does not start with expected prefix \"{prefix}\"')
        print(f'      This may cause auth failures — verify NIMA_LLM_API_KEY and NIMA_LLM_BASE_URL match')
    else:
        print(f'   ✅ Provider detected: {name} — key format looks correct')
elif base_url and 'api.openai.com' not in base_url:
    print(f'   ✅ Custom LLM endpoint: {base_url}')
else:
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
        [ -n "$VOYAGE_API_KEY" ] && echo "   ✅ VOYAGE_API_KEY is set" || { echo "   ❌ VOYAGE_API_KEY not set"; echo "      FIX: Add VOYAGE_API_KEY=pa-xxx to ~/.nima/.env"; ISSUES=$((ISSUES + 1)); }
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

# ── Affect Tagging ───────────────────────────────────────────────────────────
echo "🧠 Affect Tagging (LLM-based)"
AFFECT_MODEL="${NIMA_AFFECT_MODEL:-}"
if [ -n "$AFFECT_MODEL" ]; then
    echo "   ✅ NIMA_AFFECT_MODEL: $AFFECT_MODEL"
    OLLAMA_BASE="${NIMA_OLLAMA_BASE_URL:-http://localhost:11434}"
    echo "   ℹ️  NIMA_OLLAMA_BASE_URL: $OLLAMA_BASE"
    # Quick reachability check
    if curl -sf --max-time 2 "$OLLAMA_BASE/api/tags" > /dev/null 2>&1; then
        echo "   ✅ Ollama reachable at $OLLAMA_BASE"
    else
        echo "   ⚠️  Ollama not reachable at $OLLAMA_BASE"
        echo "      FIX: Start Ollama (ollama serve) or set NIMA_OLLAMA_BASE_URL in ~/.nima/.env"
        WARNINGS=$((WARNINGS + 1))
    fi
else
    echo "   ℹ️  NIMA_AFFECT_MODEL not set — LLM-based affect tagging disabled (opt-in)"
    echo "      To enable: Add NIMA_AFFECT_MODEL=<ollama-model> to ~/.nima/.env (e.g. llama3.2 — requires Ollama)"
fi
echo ""

# ── Federation ───────────────────────────────────────────────────────────────
echo "🔗 Federation"
_FED_ROLE="${NIMA_FEDERATION_ROLE:-disabled}"
echo "   Role: $_FED_ROLE"
case "$_FED_ROLE" in
    leaf)
        [ -n "$NIMA_FEDERATION_HUB_URL" ] \
            && echo "   ✅ NIMA_FEDERATION_HUB_URL: $NIMA_FEDERATION_HUB_URL" \
            || { echo "   ❌ NIMA_FEDERATION_HUB_URL not set"; echo "      FIX: Add NIMA_FEDERATION_HUB_URL=https://your-hub to ~/.nima/.env"; ISSUES=$((ISSUES + 1)); }
        [ -n "$NIMA_FEDERATION_NODE_ID" ] \
            && echo "   ✅ NIMA_FEDERATION_NODE_ID: $NIMA_FEDERATION_NODE_ID" \
            || { echo "   ❌ NIMA_FEDERATION_NODE_ID not set"; echo "      FIX: Add NIMA_FEDERATION_NODE_ID=leaf-yourname to ~/.nima/.env"; ISSUES=$((ISSUES + 1)); }
        _FED_KEY="${NIMA_FEDERATION_KEY_PATH:-$HOME/.nima/federation/hub.key}"
        if [ -f "$_FED_KEY" ]; then
            echo "   ✅ Federation key: $_FED_KEY"
        else
            echo "   ❌ Federation key not found: $_FED_KEY"
            echo "      FIX: Run provisioning: python3 scripts/federation_provision_leaf.py \\"
            echo "             --hub-url \$NIMA_FEDERATION_HUB_URL \\"
            echo "             --node-id \$NIMA_FEDERATION_NODE_ID \\"
            echo "             --admission-token-file -"
            ISSUES=$((ISSUES + 1))
        fi
        _FED_JWT="${_FED_KEY%.key}.jwt"
        [ -f "$_FED_JWT" ] \
            && echo "   ✅ Federation JWT: $_FED_JWT" \
            || { echo "   ⚠️  Federation JWT not found: $_FED_JWT — provisioning may not have completed"; WARNINGS=$((WARNINGS + 1)); }
        ;;
    hub)
        _FED_KEY="${NIMA_FEDERATION_KEY_PATH:-$HOME/.nima/federation/hub.key}"
        if [ -f "$_FED_KEY" ]; then
            echo "   ✅ Signing key: $_FED_KEY"
        else
            echo "   ❌ Hub signing key not found: $_FED_KEY"
            echo "      FIX: Run ./install.sh to regenerate the key"
            ISSUES=$((ISSUES + 1))
        fi
        echo "   ℹ️  Admin node: ${NIMA_FEDERATION_ADMIN_NODE_ID:-nima-hub-admin}"
        ;;
    disabled)
        echo "   ℹ️  Federation disabled — standalone mode"
        ;;
    *)
        echo "   ⚠️  Unknown role: $_FED_ROLE"
        echo "      FIX: Set NIMA_FEDERATION_ROLE=disabled|leaf|hub in ~/.nima/.env"
        WARNINGS=$((WARNINGS + 1))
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

# ── API Server Service ───────────────────────────────────────────────────────
echo "🖥️  API Server"
_API_PORT="${NIMA_API_PORT:-8766}"
if curl -sf --max-time 2 "http://localhost:$_API_PORT/health" > /dev/null 2>&1; then
    echo "   ✅ NIMA API reachable at http://localhost:$_API_PORT"
else
    echo "   ⚠️  NIMA API not reachable at http://localhost:$_API_PORT"
    _OS="$(uname -s)"
    if [ "$_OS" = "Darwin" ]; then
        _PLIST="$HOME/Library/LaunchAgents/com.nima.api.plist"
        if [ -f "$_PLIST" ]; then
            _SVC_STATUS=$(launchctl list | grep com.nima.api 2>/dev/null | awk '{print $1}')
            if [ "$_SVC_STATUS" = "-" ]; then
                echo "   ℹ️  launchd service installed but server is not running"
                echo "      FIX: launchctl start com.nima.api"
            else
                echo "   ℹ️  launchd service installed (PID: ${_SVC_STATUS:-?})"
                echo "      FIX: launchctl stop com.nima.api && launchctl start com.nima.api"
            fi
        else
            echo "   ℹ️  No persistent service found"
            echo "      FIX: Run ./install.sh to install as a launchd service, or start manually:"
            echo "        python3 -m nima_core.api.server"
        fi
    elif [ "$_OS" = "Linux" ]; then
        _SVC_FILE="$HOME/.config/systemd/user/nima-api.service"
        if [ -f "$_SVC_FILE" ]; then
            echo "   ℹ️  systemd service installed"
            echo "      FIX: systemctl --user restart nima-api"
        else
            echo "   ℹ️  No persistent service found"
            echo "      FIX: Run ./install.sh to install as a systemd service, or start manually:"
            echo "        python3 -m nima_core.api.server"
        fi
    else
        echo "      FIX: Start the API server: python3 -m nima_core.api.server"
    fi
    WARNINGS=$((WARNINGS + 1))
fi

# Claude Code hooks check
_CC_SETTINGS="$HOME/.claude/settings.json"
if [ -f "$_CC_SETTINGS" ]; then
    _HAS_RETRIEVE=$(python3 -c "
import json, sys
try:
    s = json.load(open('$_CC_SETTINGS'))
    hooks = s.get('hooks', {})
    found = any('nima_claude_hook' in str(h) for h in hooks.get('UserPromptSubmit', []))
    sys.exit(0 if found else 1)
except: sys.exit(1)
" 2>/dev/null && echo "yes" || echo "no")
    if [ "$_HAS_RETRIEVE" = "yes" ]; then
        echo "   ✅ Claude Code NIMA hooks configured"
    else
        echo "   ℹ️  Claude Code settings found but NIMA hooks not configured"
        echo "      FIX: Run ./install.sh to add hooks, or add manually to $HOME/.claude/settings.json"
    fi
else
    echo "   ℹ️  Claude Code not detected (no ~/.claude/settings.json) — skipping hook check"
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
