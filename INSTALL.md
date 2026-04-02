# Installing NIMA Core

> **Persistent memory for AI agents running on OpenClaw**
> Zero-config by default. Unified SQLite backend (`nima.db`). Local embeddings. No API keys required.

---

## Prerequisites

- **Python 3.9+** (for database and memory processing)
- **Node.js 18+** (for OpenClaw hooks)
- **OpenClaw** running

---

## Quick Install (30 seconds)

```bash
cd /path/to/nima-core
./install.sh
openclaw gateway restart
```

Done. Your bot now has persistent memory.

---

## What Gets Installed

```text
~/.nima/
├── memory/
│   └── nima.db           # Unified SQLite database (core + vector + graph)
├── affect/
│   └── affect_state.json # Emotional state
└── logs/                 # Debug logs (optional)

~/.openclaw/extensions/
├── nima-memory/          # Captures conversations
├── nima-recall-live/     # Injects relevant memories
└── nima-affect/          # Tracks emotions
```

---

## How It Works

```text
┌─────────────────────────────────────────────────────────────────────┐
│                        NIMA Memory Flow                              │
└─────────────────────────────────────────────────────────────────────┘

  USER MESSAGE
       │
       ▼
  ┌─────────────┐     message_received
  │ nima-affect │ ───────────────────────► Detect emotion
  └─────────────┘                           Update Panksepp state
       │
       ▼
  ┌──────────────────┐     before_agent_start
  │ nima-recall-live │ ──────────────────────► Query memories
  └──────────────────┘                          Score by relevance
       │                                        Inject as context (3k tokens)
       ▼
  ┌──────────┐
  │  LLM     │ ◄─── Generates response with memory context
  └──────────┘
       │
       ▼
  ┌─────────────┐     agent_end
  │ nima-memory │ ─────────────► 3-layer capture (input/contemplation/output)
  └─────────────┘                 4-phase noise filter
       │                          Store in unified SQLite
       ▼
  DATABASE (~/.nima/memory/nima.db)
```

### Event Processing Order

When using the unified `memory` slot, three processors handle different lifecycle events:

| Processor | Event | What It Does |
|-----------|-------|--------------|
| **Affect** | `message_received` | Detects emotions → Updates 7-affect state |
| **Recall** | `before_agent_start` | Searches memories → Injects context |
| **Capture** | `agent_end` | Captures conversation → Stores in DB |

> **Note:** Legacy hook names (`nima-affect`, `nima-recall-live`, `nima-memory`) are still used internally but OpenClaw 3.x+ manages them through the unified `memory` slot.

---

## Database Setup (NIMA 2.0 Unified Engine)

NIMA now uses a **single database file** at `~/.nima/memory/nima.db`.

### Unified SQLite + Extensions

The NIMA 2.0 storage layer combines:

- **SQLite** for core relational storage and operational durability
- **FTS5** for lexical/full-text retrieval
- **sqlite-vec** for in-database vector similarity search
- **GraphQLite** for native graph operations (when available)

This replaces the previous split backend model and removes cross-database sync complexity.

**Primary tables created:**

| Table | Purpose |
|-------|---------|
| `memory_nodes` | Core memory entries (text, summary, embeddings, metadata) |
| `memory_edges` | Relationships between memories |
| `memory_turns` | Conversation turn structure |
| `memory_fts` | Full-text search (FTS5 virtual table) |
| `memories_vec` | Vector index integration for semantic search |
| `nima_insights` | Dream consolidation insights |
| `nima_patterns` | Detected patterns |
| `nima_dream_runs` | Dream cycle history |
| `nima_suppressed_memories` | Pruned memories |
| `nima_pruner_runs` | Pruner history |
| `nima_lucid_moments` | Spontaneous memory surfacing |

**Location:** `~/.nima/memory/nima.db`

### Optional Graph Mode (GraphQLite)

GraphQLite is optional. When installed, NIMA enables native graph queries and algorithms over the same `nima.db` file.

- If GraphQLite is present → graph-native query path is enabled
- If GraphQLite is not present → NIMA falls back gracefully to SQL-based graph behavior

No extra database file or backend switch is required.

### Schema Initialization

The database schema **auto-creates** on first run. No manual migration needed for fresh installs.

**First-run behavior:**
1. NIMA checks `~/.nima/memory/nima.db` exists
2. If not, creates database with full schema
3. Enables WAL mode for concurrent access
4. Registers SQLite extensions (sqlite-vec, sqlean)

**Verify initialization:**
```bash
# After first run, check tables exist
sqlite3 ~/.nima/memory/nima.db ".tables"

# Expected output:
# memory_nodes  memory_edges  memory_turns  memory_fts
# memories_vec  entities      knowledge_relations  ...
```

**Force re-initialization** (if schema corrupted):
```bash
# Backup first
cp ~/.nima/memory/nima.db ~/.nima/memory/nima.db.backup.$(date +%s)

# Re-init (preserves data, adds missing tables/columns)
python3 -c "from nima_core.storage.unified_db import init_db; init_db()"
```

---

## Plugin Configuration

### Slot-Based Configuration (Recommended for NIMA 3.2.0+)

OpenClaw 3.x supports **plugin slots** — a unified memory slot that handles capture, recall, and affect in one plugin:

Add to `~/.openclaw/openclaw.json`:

```json
{
  "plugins": {
    "slots": {
      "memory": "nima-openclaw-plugin"
    },
    "entries": {
      "nima-openclaw-plugin": {
        "enabled": true,
        "identity_name": "your_bot_name",
        "baseline": "guardian",
        "skipSubagents": true,
        "skipHeartbeats": true,
        "affectEnabled": true
      }
    }
  }
}
```

**Replace `your_bot_name`** with your agent's name (e.g., "lilu", "assistant", etc.)

### Legacy Hook Configuration (Pre-3.2.0)

For older OpenClaw versions, use individual hook entries:

```json
{
  "plugins": {
    "entries": {
      "nima-memory": {
        "enabled": true,
        "identity_name": "your_bot_name"
      },
      "nima-recall-live": {
        "enabled": true
      },
      "nima-affect": {
        "enabled": true,
        "identity_name": "your_bot_name",
        "baseline": "guardian"
      }
    }
  }
}
```

### nima-memory (Captures Memories)

**What it does:**
- Captures 3 layers: input (user), contemplation (thinking), output (response)
- Applies 4-phase noise filtering
- Calculates Free Energy (FE) score for importance
- Stores in unified `nima.db`

**Key config options:**

```json
{
  "nima-memory": {
    "enabled": true,
    "identity_name": "your_bot_name",
    "skip_subagents": true,
    "skip_heartbeats": true,
    "free_energy": {
      "min_threshold": 0.2
    },
    "noise_filtering": {
      "filter_system_noise": true,
      "filter_heartbeat_mechanics": true
    }
  }
}
```

| Option | Default | Description |
|--------|---------|-------------|
| `skip_subagents` | `true` | Don't capture subagent sessions |
| `skip_heartbeats` | `true` | Don't capture heartbeat messages |
| `free_energy.min_threshold` | `0.2` | Minimum score to store (0.0-1.0) |
| `database.backend` | `"sqlite"` | Unified backend (NIMA 2.0 uses `nima.db`) |

### nima-recall-live (Injects Memories)

**What it does:**
- Fires before every agent response
- Searches memories using hybrid (vector + text) search
- Scores by ecology (relevance + recency + importance)
- Injects top results as context (3000 token budget)

**Key config options:**

```json
{
  "nima-recall-live": {
    "enabled": true,
    "skipSubagents": true
  }
}
```

### nima-affect (Emotion Tracking)

**What it does:**
- Detects emotions from text (VADER sentiment + lexicon)
- Updates Panksepp 7-affect state (SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY)
- Modulates responses based on emotional state
- Supports personality archetypes

**Key config options:**

```json
{
  "nima-affect": {
    "enabled": true,
    "identity_name": "your_bot_name",
    "baseline": "guardian",
    "skipSubagents": true
  }
}
```

**Archetypes:**
- `"guardian"` — Protective, cautious, caring
- `"explorer"` — Curious, adventurous, bold
- `"trickster"` — Playful, mischievous, creative
- `"empath"` — Sensitive, emotional, compassionate
- `"sage"` — Wise, thoughtful, measured

---

## Embedding Providers

Embeddings power the semantic search in memory recall.

### Local (Default — No API Key)

- **Dimensions:** 384
- **Cost:** Free
- **Network:** Zero external calls
- **Setup:** None required

```bash
# Optional: Install for better local embeddings
pip install sentence-transformers
```

### Voyage AI (Best Quality)

- **Dimensions:** 1024
- **Cost:** $0.12/1M tokens
- **Network:** voyage.ai

```bash
export NIMA_EMBEDDER=voyage
export VOYAGE_API_KEY=pa-xxx
```

### OpenAI

- **Dimensions:** 1536
- **Cost:** $0.13/1M tokens
- **Network:** openai.com

```bash
export NIMA_EMBEDDER=openai
export OPENAI_API_KEY=sk-xxx
```

### Ollama (Local GPU)

- **Dimensions:** 768 (varies by model)
- **Cost:** Free
- **Network:** localhost only

```bash
# Start Ollama server
ollama serve

# Pull embedding model
ollama pull nomic-embed-text

# Configure NIMA
export NIMA_EMBEDDER=ollama
export NIMA_OLLAMA_MODEL=nomic-embed-text
```

---

## Troubleshooting

### "No memories being captured"

**Symptoms:** Database stays empty, no context injection

**Check:**
1. Is `nima-memory` enabled in `openclaw.json`?
2. Did you run `openclaw gateway restart`?
3. Check logs: `tail -f ~/.nima/logs/nima-*.log`
4. Is the database writable?
   ```bash
   python3 -c "import sqlite3, os; c=sqlite3.connect(os.path.expanduser('~/.nima/memory/nima.db')); c.execute('SELECT 1'); print('OK')"
   ```

### "Recall not injecting context"

**Symptoms:** Agent doesn't reference past conversations

**Check:**
1. Is `nima-recall-live` enabled?
2. Are there memories in the database?
   ```bash
   sqlite3 ~/.nima/memory/nima.db "SELECT COUNT(*) FROM memory_nodes"
   ```
3. Is the hook firing? Check for `[NIMA RECALL]` in logs

### "Vector/graph features unavailable"

**Symptoms:** Semantic vector recall degraded or graph-native features unavailable

**Check/Fix:**
1. Run `./scripts/doctor.sh` and verify `sqlite-vec` + GraphQLite checks
2. Confirm you are on the NIMA 2.0 unified DB (`~/.nima/memory/nima.db`)
3. Re-run install if extensions are missing: `./install.sh`

### "Database locked"

**Symptoms:** `database is locked` errors

**Cause:** Multiple processes accessing SQLite without WAL mode

**Fix:**
```bash
# Check WAL mode is enabled
sqlite3 ~/.nima/memory/nima.db "PRAGMA journal_mode"
# Should return: wal

# If not, enable it
sqlite3 ~/.nima/memory/nima.db "PRAGMA journal_mode=WAL"
```

### "Hook not loading"

**Symptoms:** No `[NIMA]` messages in logs, hooks don't fire

**Check:**
1. Hooks exist at `~/.openclaw/extensions/nima-*/`
2. Each hook has `openclaw.plugin.json`
3. `openclaw.json` has correct plugin entries
4. Run `openclaw gateway restart`

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `NIMA_DATA_DIR` | `~/.nima` | Data directory override |
| `NIMA_EMBEDDER` | `local` | Embedding provider: `local`, `voyage`, `openai`, `ollama` |
| `VOYAGE_API_KEY` | — | Required if `NIMA_EMBEDDER=voyage` |
| `OPENAI_API_KEY` | — | Required if `NIMA_EMBEDDER=openai` |
| `NIMA_OLLAMA_MODEL` | — | Model name for Ollama embeddings |
| `NIMA_LOG_LEVEL` | `INFO` | Logging verbosity |
| `NIMA_DEBUG_RECALL` | — | Set to `1` for recall debugging |

---

## Advanced: Full Schema Reference

### SQLite Tables

#### `memory_nodes`
Core memory storage.

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER PK | Auto-increment ID |
| `timestamp` | INTEGER | Unix timestamp |
| `layer` | TEXT | Layer: `input`, `contemplation`, `output` |
| `text` | TEXT | Original text |
| `summary` | TEXT | Summarized version |
| `who` | TEXT | Speaker identifier |
| `affect_json` | TEXT | JSON of emotional state |
| `session_key` | TEXT | Session identifier |
| `conversation_id` | TEXT | Conversation identifier |
| `turn_id` | TEXT | Turn identifier |
| `embedding` | BLOB | Vector embedding |
| `fe_score` | REAL | Free Energy score (0.0-1.0) |
| `strength` | REAL | Memory strength |
| `decay_rate` | REAL | Decay rate |
| `last_accessed` | INTEGER | Last access timestamp |
| `is_ghost` | INTEGER | Ghosted (duplicate) flag |
| `dismissal_count` | INTEGER | Times dismissed |

#### `memory_edges`
Relationships between memories.

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER PK | Auto-increment ID |
| `source_id` | INTEGER | Source node ID |
| `target_id` | INTEGER | Target node ID |
| `relation` | TEXT | Relation type |
| `weight` | REAL | Edge weight |

#### `memory_turns`
Conversation turn structure.

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER PK | Auto-increment ID |
| `turn_id` | TEXT | Unique turn ID |
| `input_node_id` | INTEGER | Input node FK |
| `contemplation_node_id` | INTEGER | Contemplation node FK |
| `output_node_id` | INTEGER | Output node FK |
| `timestamp` | INTEGER | Unix timestamp |
| `affect_json` | TEXT | Emotional state |

#### `memory_fts`
FTS5 virtual table for full-text search.

### Dream Consolidation Tables

- `nima_insights` — Extracted insights
- `nima_patterns` — Detected patterns
- `nima_dream_runs` — Dream cycle history
- `nima_suppressed_memories` — Pruned memories
- `nima_pruner_runs` — Pruner history
- `nima_lucid_moments` — Spontaneous surfacing

---

## Cron Jobs

NIMA requires a set of scheduled cron jobs to run its full cognitive lifecycle — memory pruning, dream consolidation, embedding indexing, and precognitive context prep. These are **OpenClaw cron jobs** stored in `~/.openclaw/cron/jobs.json`.

All jobs use the standard naming convention below. Running `./scripts/doctor.sh` will tell you which ones are missing.

### Standard NIMA Cron Jobs

| Job Name | Schedule | Priority | Purpose |
|----------|----------|----------|---------|
| `nima-dream-consolidation` | daily 2AM | **critical** | dream-consolidates memories → insights & patterns |
| `nima-memory-pruner` | daily 2AM | **critical** | prunes low-value memories to keep DB lean |
| `nima-embedding-index` | daily 3AM | **critical** | backfills sqlite-vec embeddings / semantic index |
| `nima-precognition-miner` | daily 6AM | **critical** | mines patterns → generates precognitions |
| `nima-precognitive-actions` | every 4h | **critical** | pre-warms context cache for session injection |
| `nima-delta-scorer` | daily 3:30AM | recommended | scores memory deltas for importance/novelty |
| `nima-deduplication` | weekly Sunday 4AM | recommended | deduplicates near-duplicate memories |
| `lucid-memory-moments` | 4x/day (10AM/2PM/6PM/8PM) | recommended | spontaneous memory surfacing during active hours |

### Adding All Cron Jobs

Add the following to `~/.openclaw/cron/jobs.json` under the `"jobs"` array. Replace:
- `YOUR_NIMA_REPO` → path to your nima-core clone (e.g. `~/.nima/repo`)
- `YOUR_PYTHON` → path to the Python interpreter you actually run NIMA with (native `python3`, uv-managed `.venv`, or platform-specific equivalent)
- `YOUR_TELEGRAM_ID` → your Telegram user ID for delivery notifications

> **Windows (Jac-style):** Use forward-slash paths for Python and set `PYTHONPATH` explicitly:
> `C:/Users/YourUser/.openclaw/workspace/.venv/Scripts/python.exe`

```json
[
  {
    "id": "nima-dream-consolidation",
    "agentId": "main",
    "name": "nima-dream-consolidation",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 2 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "Run NIMA dream consolidation. Execute: PYTHONPATH=YOUR_NIMA_REPO YOUR_PYTHON -c \"import sys; sys.path.insert(0,'YOUR_NIMA_REPO'); from nima_core.dream_consolidation import consolidate; r=consolidate(hours=24); print(f'Dreams: {r.get(\\\"memories_in\\\",0)} memories, {r.get(\\\"patterns\\\",0)} patterns, {r.get(\\\"insights\\\",0)} insights')\". Report the results.",
      "model": "anthropic/claude-sonnet-4-6",
      "timeoutSeconds": 600
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-memory-pruner",
    "agentId": "main",
    "name": "nima-memory-pruner",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 2 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "Run NIMA memory pruning. Execute: PYTHONPATH=YOUR_NIMA_REPO YOUR_PYTHON -m nima_core.memory_pruner prune --min-age 1 --live. Report the results.",
      "model": "anthropic/claude-sonnet-4-6",
      "timeoutSeconds": 300
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-embedding-index",
    "agentId": "main",
    "name": "nima-embedding-index",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 3 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "Run NIMA embedding backfill. Execute: VOYAGE_API_KEY=YOUR_VOYAGE_KEY NIMA_HOME=YOUR_NIMA_HOME YOUR_PYTHON YOUR_NIMA_REPO/openclaw_hooks/nima-memory/embeddings.py backfill 64. If output contains 'no_signal' or '0 remaining', output NOTHING and stop. Otherwise report progress.",
      "model": "anthropic/claude-sonnet-4-6",
      "timeoutSeconds": 300
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-delta-scorer",
    "agentId": "main",
    "name": "nima-delta-scorer",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "30 3 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "Run NIMA delta scoring. Execute: NIMA_HOME=YOUR_NIMA_HOME YOUR_PYTHON -m nima_core.delta_scorer score. If output contains 'no_signal', output NOTHING and stop. Otherwise report nodes scored, decayed, and ghosted.",
      "model": "anthropic/claude-sonnet-4-6",
      "timeoutSeconds": 120
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-precognition-miner",
    "agentId": "main",
    "name": "nima-precognition-miner",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 6 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "Run NIMA precognition mining. Execute: PYTHONPATH=YOUR_NIMA_REPO YOUR_PYTHON -m nima_core.precognition mine. If the output contains \\\"status\\\": \\\"no_signal\\\" or \\\"no_patterns\\\", output NOTHING and stop. Otherwise report how many patterns and precognitions were generated.",
      "model": "anthropic/claude-sonnet-4-6",
      "timeoutSeconds": 120
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-precognitive-actions",
    "agentId": "main",
    "name": "nima-precognitive-actions",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 */4 * * *", "tz": "America/New_York", "staggerMs": 300000 },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "Run NIMA precognitive actions preparation. Execute: PYTHONPATH=YOUR_NIMA_REPO YOUR_PYTHON -m nima_core.cognition.precog_actions prepare. If the output contains \\\"status\\\": \\\"no_signal\\\" or \\\"status\\\": \\\"no_predictions\\\", output NOTHING and stop. Otherwise report winning tier, recommended model, mood, and actions completed.",
      "model": "anthropic/claude-sonnet-4-6",
      "timeoutSeconds": 60
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-deduplication",
    "agentId": "main",
    "name": "nima-deduplication",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 4 * * 0", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "Run NIMA Darwinian deduplication. Execute: NIMA_HOME=YOUR_NIMA_HOME YOUR_PYTHON -m nima_core.darwinism --seeds 50 --db YOUR_NIMA_HOME/memory/nima.db. If output contains 'no_signal' or '0 clusters', output NOTHING and stop. Otherwise report clusters found and memories ghosted.",
      "model": "anthropic/claude-sonnet-4-6",
      "timeoutSeconds": 300
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "lucid-memory-moments",
    "agentId": "main",
    "name": "lucid-memory-moments",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 10,14,18,20 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "Run NIMA lucid memory moments. Execute: PYTHONPATH=YOUR_NIMA_REPO YOUR_PYTHON -m nima_core.lucid_moments surface. If the output is empty or contains \\\"status\\\": \\\"no_signal\\\", output NOTHING and stop. Otherwise report any memories surfaced.",
      "model": "anthropic/claude-sonnet-4-6",
      "timeoutSeconds": 60
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  }
]
```

After editing `jobs.json`, restart the gateway: `openclaw gateway restart`

---

## Precognitive Actions (detail)

NIMA can pre-warm context *before* your sessions start by predicting what topics are likely and preparing relevant data (model tier, git status, recent memories, mood). This is called **precognitive actions**.

### How It Works

```text
Every 4 hours (cron):
  1. Read active precognitions from precognitions.sqlite
  2. Classify predictions into domains (coding, business, research, etc.)
  3. Resolve best model tier (deep/fast/balanced/vision) from openclaw.json
  4. Run preparation actions (git status, open PRs, memory recall, etc.)
  5. Write ~/.nima/precog_prep/latest.json (TTL: 4 hours)

At session start (before_agent_start hook):
  6. get_prep_context() reads the cache → injects "🔮 Prep: ..." context
```

> See the **Cron Jobs** section above for the full set of required jobs including these two.
> The precog jobs are already included in the complete job list.

### Checking Precog Status

```bash
# Check what's cached
python3 -m nima_core.cognition.precog_actions status

# Run manually
PYTHONPATH=~/.nima/repo python3 -m nima_core.cognition.precog_actions prepare

# Get the context string that gets injected at session start
python3 -m nima_core.cognition.precog_actions context

# Clear the cache
python3 -m nima_core.cognition.precog_actions clear
```

### Model Tiers

Instead of hardcoding model names, precog resolves **capability tiers** from your `openclaw.json` providers:

| Tier | Best for | Resolved by |
|------|----------|-------------|
| `deep` | Research, synthesis, architecture | Keywords: opus, o1, o3, pro, r1; prefers reasoning=true |
| `fast` | Coding sprints, quick tasks | Keywords: haiku, flash, mini, nano, lite |
| `balanced` | General work, marketing | Keywords: sonnet, gpt-4, gemini, qwen |
| `vision` | Image-needed tasks | Requires image in model input |

The winning tier is determined by vote across all active precognitions' detected domains.

### Supported Domains

`coding` · `architecture` · `debugging` · `research` · `learning` · `marketing` · `content` · `creative` · `business` · `finance` · `sales` · `ops` · `security` · `data` · `communication` · `personal` · `philosophy` · `general`

---

## Next Steps

1. **Configure your bot name** in `openclaw.json`
2. **Restart OpenClaw**: `openclaw gateway restart`
3. **Test memory**: Have a conversation, then ask "what do you remember?"
4. **Set up NIMA cron jobs** (see [Cron Jobs](#cron-jobs) above) for full cognitive lifecycle
5. **Check the dashboard**: `python3 -m nima_core.dashboard` (optional)

---

## Migrating from NIMA 3.1.x to 3.2.0

If you have existing data from NIMA 3.1.x (pre-unified-storage era), migrate it into the unified database:

### Automatic Migration (Recommended)

```bash
# Run the migration script
python3 -m nima_core.storage.migrate_to_unified_db

# Verify migration
ls -lh ~/.nima/memory/nima.db
```

### What Gets Migrated

| Data | Status | Notes |
|------|--------|-------|
| Memory nodes | ✅ Migrated | All text, embeddings, metadata |
| Embeddings | ✅ Migrated | Re-indexed in sqlite-vec |
| Graph edges | ✅ Migrated | Relationships preserved |
| Affect history | ✅ Migrated | Emotional state timeline |
| Raw transcripts | ⚠️ Optional | Large; migrate with `--include-raw` |

### Post-Migration

```bash
# Old databases backed up to:
~/.nima/memory/backup/
├── graph.sqlite.bak          # Pre-migration graph
├── embedding_cache.db.bak  # Old embeddings
└── ladybug.lbug.bak        # Legacy Ladybug snapshot kept only as an archival backup

# Remove backups after verifying:
rm -rf ~/.nima/memory/backup/
```

---

## Manual Installation (If install.sh Fails)

### Step 1: Python Dependencies

Use the Python interpreter you plan to run in production. Native Python 3.14 is now a validated path, and a project-local uv environment also works well. A dedicated `~/.nima/venv` is no longer required.

```bash
# Native install (validated runtime path on Python 3.14+)
python3 -m pip install nima-core

# Or from a repo checkout with uv-managed dependencies
uv sync
uv run python -m pip install -e .

# Optional extras
python3 -m pip install "nima-core[vector,dev]"
```

### Step 2: SQLite Extensions (Critical)

```bash
# Required extensions
python3 -m pip install sqlite-vec>=0.1.7
python3 -m pip install sqlean.py>=3.50.4.5

# Optional but recommended
python3 -m pip install graphqlite  # For graph queries
```

### Step 3: Node.js Hooks

```bash
# Install hooks to OpenClaw extensions
cp -r openclaw_hooks/nima-memory ~/.openclaw/extensions/
cp -r openclaw_hooks/nima-recall-live ~/.openclaw/extensions/
cp -r openclaw_hooks/nima-affect ~/.openclaw/extensions/

# Install Node dependencies
cd ~/.openclaw/extensions/nima-memory && npm install
cd ~/.openclaw/extensions/nima-recall-live && npm install
cd ~/.openclaw/extensions/nima-affect && npm install
```

### Step 4: Database Initialization

```bash
# Schema auto-creates on first run, or initialize manually:
python3 -c "from nima_core.storage.unified_db import init_db; init_db()"

# Verify
ls -lh ~/.nima/memory/nima.db
```

---

## Troubleshooting

### Issue: "sqlite-vec extension not found"

**Cause**: Extension not installed or not in Python path.

**Fix**:
```bash
python3 -m pip install sqlite-vec
python3 -c "import sqlite_vec; print(sqlite_vec.loadable_path())"
```

### Issue: "Permission denied: ~/.nima/memory"

**Fix**:
```bash
# Create directory with correct permissions
mkdir -p ~/.nima/memory ~/.nima/affect ~/.nima/logs
chmod 755 ~/.nima
```

### Issue: Schema version mismatch / "table not found"

**Fix**: Force schema initialization:
```bash
# Backup first
cp ~/.nima/memory/nima.db ~/.nima/memory/nima.db.backup

# Re-initialize (preserves data, adds missing tables/columns)
python3 -m nima_core.storage.unified_db --init
```

### Issue: Migration script fails

**Common causes**:
- Legacy source files are incomplete or corrupted
- Migration was pointed at the wrong legacy data directory

**Fix**:
```bash
# Dry run first
python3 -m nima_core.storage.migrate_to_unified_db --dry-run

# Verbose output
python3 -m nima_core.storage.migrate_to_unified_db --verbose

# Force migration (skip validation)
python3 -m nima_core.storage.migrate_to_unified_db --force
```

### Issue: "nima.db locked" / Database busy

**Cause**: Another process holding the database.

**Fix**:
```bash
# Check for zombie processes
ps aux | grep nima

# If gateway is stuck
openclaw gateway stop

# Force unlock (last resort)
rm -f ~/.nima/memory/nima.db-journal ~/.nima/memory/nima.db-wal
```

---

## Support

- **Docs:** https://nima-core.ai
- **GitHub:** https://github.com/lilubot/nima-core
- **Issues:** https://github.com/lilubot/nima-core/issues
