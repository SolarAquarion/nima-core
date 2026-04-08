# Installing NIMA Core

> **Persistent memory for AI agents running on OpenClaw**
> Zero-config by default. SQLite backend. Local embeddings. No API keys required.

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
│   └── graph.sqlite      # SQLite database (10+ tables)
├── affect/
│   └── affect_state.json # Emotional state
└── logs/                 # Debug logs (optional)

~/.openclaw/extensions/
└── nima-openclaw-plugin/ # Unified plugin: capture + recall + affect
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
  ┌─────────────────────┐     message_received
  │ nima-openclaw-plugin│ ───────────────────────► Detect emotion
  │    (Affect System)  │                          Update Panksepp state
  └─────────────────────┘
       │
       ▼
  ┌─────────────────────┐     before_agent_start
  │ nima-openclaw-plugin│ ──────────────────────► Query memories
  │   (Recall System)   │                          Score by relevance
  └─────────────────────┘                          Inject as context (3k tokens)
       │
       ▼
  ┌──────────┐
  │  LLM     │ ◄─── Generates response with memory context
  └──────────┘
       │
       ▼
  ┌─────────────────────┐     agent_end
  │ nima-openclaw-plugin│ ─────────────► 3-layer capture (input/contemplation/output)
  │  (Memory System)    │                  4-phase noise filter
  └─────────────────────┘                  Store in SQLite
       │
       ▼
  DATABASE (~/.nima/memory/graph.sqlite)
```

### Plugin Event Order

| Event | System | What It Does |
|-------|--------|--------------|
| `message_received` | **Affect** | Detects emotions → Updates 7-affect state |
| `before_agent_start` | **Recall** | Searches memories → Injects context |
| `agent_end` | **Memory** | Captures conversation → Stores in DB |

All three systems run through the unified `nima-openclaw-plugin`.

---

## Database Setup

### SQLite (Default — Recommended)

**Why SQLite?**
- Zero configuration
- Single file (`~/.nima/memory/graph.sqlite`)
- Fast enough for most use cases
- No external dependencies

**Tables Created:**

| Table | Purpose |
|-------|---------|
| `memory_nodes` | Core memory entries (text, summary, embeddings, metadata) |
| `memory_edges` | Relationships between memories |
| `memory_turns` | Conversation turn structure |
| `memory_fts` | Full-text search (FTS5 virtual table) |
| `nima_insights` | Dream consolidation insights |
| `nima_patterns` | Detected patterns |
| `nima_dream_runs` | Dream cycle history |
| `nima_suppressed_memories` | Pruned memories |
| `nima_pruner_runs` | Pruner history |
| `nima_lucid_moments` | Spontaneous memory surfacing |

**Location:** `~/.nima/memory/graph.sqlite`

---

## Hook Configuration

### Adding to openclaw.json

Add this to `~/.openclaw/openclaw.json`:

```json
{
  "plugins": {
    "slots": {
      "memory": "nima-openclaw-plugin"
    },
    "entries": {
      "nima-openclaw-plugin": {
        "enabled": true,
        "identityName": "your_bot_name",
        "baseline": "guardian",
        "affectEnabled": true,
        "topK": 7,
        "skipSubagents": true,
        "skipHeartbeats": true
      }
    }
  }
}
```

**Replace `your_bot_name`** with your agent's name (e.g., "lilu", "assistant", etc.)

### Unified Plugin Configuration

The `nima-openclaw-plugin` combines three systems:

| System | Function | Key Options |
|--------|----------|-------------|
| **Memory Capture** | Stores conversations with 4-phase filtering | `skipSubagents`, `skipHeartbeats` |
| **Live Recall** | Injects relevant memories before responses | `topK`, `retrieveMethod` |
| **Affect Tracking** | Panksepp 7-affect emotion system | `affectEnabled`, `baseline` |

**Key config options:**

```json
{
  "nima-openclaw-plugin": {
    "enabled": true,
    "identityName": "your_bot_name",
    "baseline": "guardian",
    "affectEnabled": true,
    "topK": 7,
    "retrieveMethod": "hebbian_rrf",
    "skipSubagents": true,
    "skipHeartbeats": true,
    "memoryTypes": ["episodic", "semantic", "profile", "case", "skill"]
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
1. Is `nima-openclaw-plugin` enabled in `openclaw.json`?
2. Did you run `openclaw gateway restart`?
3. Check logs: `tail -f ~/.nima/logs/nima-*.log`
4. Is the database writable?
   ```bash
   python3 -c "import sqlite3, os; c=sqlite3.connect(os.path.expanduser('~/.nima/memory/graph.sqlite')); c.execute('SELECT 1'); print('OK')"
   ```

### "Recall not injecting context"

**Symptoms:** Agent doesn't reference past conversations

**Check:**
1. Is `nima-openclaw-plugin` enabled?
2. Are there memories in the database?
   ```bash
   sqlite3 ~/.nima/memory/graph.sqlite "SELECT COUNT(*) FROM memory_nodes"
   ```
3. Is the plugin firing? Check for `[NIMA RECALL]` in logs

### "Database locked"

**Symptoms:** `database is locked` errors

**Cause:** Multiple processes accessing SQLite without WAL mode

**Fix:**
```bash
# Check WAL mode is enabled
sqlite3 ~/.nima/memory/graph.sqlite "PRAGMA journal_mode"
# Should return: wal

# If not, enable it
sqlite3 ~/.nima/memory/graph.sqlite "PRAGMA journal_mode=WAL"
```

### "Plugin not loading"

**Symptoms:** No `[NIMA]` messages in logs, plugin doesn't fire

**Check:**
1. Plugin exists at `~/.openclaw/extensions/nima-openclaw-plugin/`
2. Plugin has `openclaw.plugin.json`
3. `openclaw.json` has correct plugin entry
4. Run `openclaw gateway restart`

---

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `NIMA_DATA_DIR` | `~/.nima` | Data directory override |
| `NIMA_CORE_PATH` | `~/.openclaw/workspace/nima-core` | Path to nima-core repo |
| `NIMA_LLM_MODEL` | `ministral-3:14b-cloud` | Default model for all jobs |
| `NIMA_LLM_BASE_URL` | `http://localhost:11434/v1` | Default LLM endpoint |
| `NIMA_LLM_PROVIDER` | `openai` | Provider type (openai, anthropic, etc.) |
| `OLLAMA_CLOUD_API_KEY` | — | API key for cloud Ollama |
| `NIMA_EMBEDDER` | `local` | Embedding provider: `local`, `voyage`, `openai`, `ollama` |
| `VOYAGE_API_KEY` | — | Required if `NIMA_EMBEDDER=voyage` |
| `OPENAI_API_KEY` | — | Required if `NIMA_EMBEDDER=openai` |
| `NIMA_OLLAMA_MODEL` | — | Model name for Ollama embeddings |
| `NIMA_LOG_LEVEL` | `INFO` | Logging verbosity |
| `NIMA_DEBUG_RECALL` | — | Set to `1` for recall debugging |
| `NIMA_SOMNI_ENABLED` | `1` | Enable SOMNI dream consolidation |
| `NIMA_SOMNI_HEBBIAN_DECAY` | `0.95` | Hebbian edge decay rate per cycle |
| `NIMA_SOMNI_VECTOR_DIM` | `512` | Dream vector dimensionality |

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

### SOMNI Tables (v4.0.0)

- `dream_vectors` — Dream embedding vectors for consolidation
- `somni_consolidation_runs` — SOMNI dream cycle history and metrics
- `dream_memories` — Dream-generated synthetic memories
- `hebbian_edges` — Hebbian association weights between memories
- `ner_annotations` — Named entity recognition results per memory

---

## Cron Jobs

NIMA requires a set of scheduled cron jobs to run its full cognitive lifecycle — memory pruning, dream consolidation, embedding indexing, and precognitive context prep. These are **OpenClaw cron jobs** stored in `~/.openclaw/cron/jobs.json`.

All jobs use the standard naming convention below. Running `./scripts/doctor.sh` will tell you which ones are missing.

### Standard NIMA Cron Jobs

| Job Name | Schedule | Priority | Purpose |
|----------|----------|----------|---------|
| `nima-dream-consolidation` | daily 2AM | **critical** | dream-consolidates memories → insights & patterns |
| `nima-memory-pruner` | daily 2AM | **critical** | prunes low-value memories to keep DB lean |
| `nima-embedding-index` | daily 3AM | **critical** | rebuilds FAISS/embedding index for semantic search |
| `nima-precognition-miner` | daily 6AM | **critical** | mines patterns → generates precognitions |
| `nima-precognitive-actions` | every 4h | **critical** | pre-warms context cache for session injection |
| `nima-delta-scorer` | daily 3:30AM | recommended | scores memory deltas for importance/novelty |
| `nima-deduplication` | weekly Sunday 4AM | recommended | deduplicates near-duplicate memories |
| `lucid-memory-moments` | 4x/day (10AM/2PM/6PM/8PM) | recommended | spontaneous memory surfacing during active hours |

### Adding All Cron Jobs

Add the following to `~/.openclaw/cron/jobs.json` under the `"jobs"` array.

> **Model selection:** Jobs read `NIMA_LLM_MODEL` and `NIMA_LLM_BASE_URL` from environment. Set in `~/.nima/.env` or shell profile. Defaults to `ministral-3:14b-cloud` at `http://localhost:11434/v1`.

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
      "message": "Run NIMA dream consolidation. Execute: NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER OLLAMA_CLOUD_API_KEY=$OLLAMA_CLOUD_API_KEY PYTHONPATH=$NIMA_CORE_PATH /usr/bin/python3 -c \"import sys; sys.path.insert(0,'$NIMA_CORE_PATH'); from nima_core.dream_consolidation import consolidate; r=consolidate(hours=24); print(f'Dreams: {r.get(\\\"memories_in\\\",0)} memories, {r.get(\\\"patterns\\\",0)} patterns, {r.get(\\\"insights\\\",0)} insights')\". Report the results.",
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
      "message": "Run NIMA memory pruning. Execute: NIMA_CAPTURE_CLI=$NIMA_CORE_PATH/scripts/capture.py NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER OLLAMA_CLOUD_API_KEY=$OLLAMA_CLOUD_API_KEY PYTHONPATH=$NIMA_CORE_PATH /usr/bin/python3 -m nima_core.memory_pruner --min-age 1 --live. Report the results.",
      "timeoutSeconds": 600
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
      "message": "Run NIMA embedding backfill. Execute: NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER OLLAMA_CLOUD_API_KEY=$OLLAMA_CLOUD_API_KEY PYTHONPATH=$NIMA_CORE_PATH /usr/bin/python3 $NIMA_CORE_PATH/scripts/backfill_embeddings.py --batch-size 64. If output contains 'no_signal' or '0 remaining', output NOTHING and stop. Otherwise report progress.",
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
      "message": "Run NIMA delta scoring. Execute: NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER OLLAMA_CLOUD_API_KEY=$OLLAMA_CLOUD_API_KEY PYTHONPATH=$NIMA_CORE_PATH /usr/bin/python3 -m nima_core.delta_scorer score. If output contains 'no_signal', output NOTHING and stop. Otherwise report nodes scored, decayed, and ghosted.",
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
      "message": "Run NIMA precognition mining. Execute: NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER OLLAMA_CLOUD_API_KEY=$OLLAMA_CLOUD_API_KEY PYTHONPATH=$NIMA_CORE_PATH /usr/bin/python3 -m nima_core.precognition mine. If output contains \\\"status\\\": \\\"no_signal\\\", output NOTHING and stop. Otherwise report patterns generated.",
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
      "message": "Run NIMA precognitive actions preparation. Execute: NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER OLLAMA_CLOUD_API_KEY=$OLLAMA_CLOUD_API_KEY PYTHONPATH=$NIMA_CORE_PATH /usr/bin/python3 -m nima_core.cognition.precog_actions prepare. If output contains \\\"status\\\": \\\"no_signal\\\" or \\\"status\\\": \\\"no_predictions\\\", output NOTHING and stop. Otherwise report winning tier, recommended model, mood, and actions completed.",
      "timeoutSeconds": 120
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
      "message": "Run NIMA Darwinian deduplication. Execute: NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER OLLAMA_CLOUD_API_KEY=$OLLAMA_CLOUD_API_KEY PYTHONPATH=$NIMA_CORE_PATH /usr/bin/python3 -m nima_core.darwinism --seeds 50. If output contains 'no_signal' or '0 clusters', output NOTHING and stop. Otherwise report clusters found and memories ghosted.",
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
      "message": "Run NIMA lucid memory moments. Execute: NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER OLLAMA_CLOUD_API_KEY=$OLLAMA_CLOUD_API_KEY PYTHONPATH=$NIMA_CORE_PATH /usr/bin/python3 -m nima_core.lucid_moments --status. If output is empty or contains 'no_signal', output NOTHING and stop.",
      "timeoutSeconds": 180
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  }
]
```

### Environment Variables for Cron Jobs

Set these in `~/.nima/.env` or your shell profile:

| Variable | Default | Description |
|----------|---------|-------------|
| `NIMA_CORE_PATH` | `~/.openclaw/workspace/nima-core` | Path to nima-core repo |
| `NIMA_LLM_MODEL` | `ministral-3:14b-cloud` | Model for all jobs |
| `NIMA_LLM_BASE_URL` | `http://localhost:11434/v1` | LLM endpoint |
| `NIMA_LLM_PROVIDER` | `openai` | Provider type |
| `OLLAMA_CLOUD_API_KEY` | — | API key (if needed) |

> **Note:** The `$VARIABLE` syntax in job messages will be resolved from the environment when the cron job runs. Ensure these are set in the cron execution context (e.g., via `~/.nima/.env` sourced by the shell, or set explicitly in openclaw.json env section).

After editing `jobs.json`, restart the gateway: `openclaw gateway restart`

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
PYTHONPATH=~/.openclaw/workspace/nima-core python3 -m nima_core.cognition.precog_actions prepare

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

## Support

- **Docs:** https://nima-core.ai
- **GitHub:** https://github.com/lilubot/nima-core
- **Issues:** https://github.com/lilubot/nima-core/issues
