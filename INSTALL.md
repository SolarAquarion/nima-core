# Installing NIMA Core

> **Persistent memory for AI agents running on OpenClaw**
> Zero-config by default. SQLite backend. Local embeddings. No API keys required.

---

## Prerequisites

- **Python 3.10+** (for database and memory processing)
- **Node.js 18+** (for OpenClaw hooks)
- **OpenClaw** running
- **uv** — auto-installed by `install.sh` if not present (`curl -LsSf https://astral.sh/uv/install.sh | sh`)

---

## Quick Install (30 seconds)

```bash
cd /path/to/nima-core
bash install.sh
openclaw gateway restart
```

`install.sh` will automatically:
- Check Python 3.10+ and git
- Install `uv` if not present and create a `.venv`
- Install all Python dependencies into the venv
- Copy the plugin to `~/.openclaw/extensions/`
- Run `scripts/doctor.sh` to verify the installation

Done. Your bot now has persistent memory.

---

## What Gets Installed

```text
~/.nima/
├── memory/
│   └── nima.db           # Unified SQLite database (25+ tables)
├── backups/              # Timestamped snapshots from backup_nima_db.py
├── affect/
│   └── affect_state.json # Emotional state
└── logs/                 # Debug logs (optional)

~/.openclaw/extensions/
└── nima-openclaw-plugin/ # Unified plugin: capture + recall + affect
```

> **Note:** the database file is `nima.db`, not `graph.sqlite`. Older installs
> had a split `graph.sqlite` + vector store — see
> [docs/MIGRATION_PATH.md](docs/MIGRATION_PATH.md) for the migration.

> **Hermes users:** See [`hermes-memory-plugin/README.md`](hermes-memory-plugin/README.md) for the Hermes memory provider plugin installation.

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
  DATABASE (~/.nima/memory/nima.db)
```

### Plugin Event Order

The unified `nima-openclaw-plugin` registers both modern and legacy hook names for compatibility:

| Modern Hook | Legacy Hook | System | What It Does |
|--------|--------|--------|--------------|
| `onMessageReceived` | `message_received` | **Affect** | Detects emotions → Updates 7-affect state |
| `onBeforePromptBuild` | `before_agent_start` | **Recall** | Searches memories → Injects context |
| `onAfterModelResponse` | `agent_end` | **Memory** | Captures conversation → Stores in DB |

All three systems run through the unified `nima-openclaw-plugin`. The plugin uses a plain-module export pattern (standard OpenClaw SDK) — **not** `definePluginEntry` (which does not exist in the SDK).

---

## Database Setup

### SQLite (Default — Recommended)

**Why SQLite?**
- Zero configuration
- Single file (`~/.nima/memory/nima.db`)
- Fast enough for most use cases — retrieve() p50 ~2 ms on 30 k rows
- No external dependencies

**Tables Created (25+):**

| Table | Purpose |
|-------|---------|
| `memory_nodes` | Core memory storage — text, summary, embedding BLOB, lobe/region/cortex spatial labels, namespace, core_fact, topic, affect_signal JSON, entities JSON cache, relationships JSON cache, memory_type, importance_hint |
| `memory_edges` | Memory-to-memory semantic relationships |
| `memory_turns` | Conversation-turn structure |
| `memory_fts` | Full-text search (FTS5 virtual) |
| `memories_vec` | Vector embeddings (sqlite-vec virtual, float[768]) |
| `hebbian_edges` | Co-activation weights for graph retrieval |
| `entities` | NER-extracted entities (name, type uppercase canonical: PERSON/CONCEPT/TECHNOLOGY/TOOL/PRODUCT/PROJECT/ORG/EVENT/LOCATION/DATE/URL/EMAIL/IP_ADDRESS/AGENT) |
| `memory_entities` | Memory↔entity junction |
| `knowledge_relations` | Entity↔entity relationships (source, relation, target) |
| `memory_kernels` | Structured enrichment output (core_fact, topic, memory_type, entities_json, relations_json, affect_signal, importance_hint) |
| `memory_affective_tags` | Panksepp 7-affect tags per memory |
| `entity_affective_profiles` | Rolling affect profile per entity |
| `response_patterns` | Learned affective response shapes for retrieval |
| `admission_keys` | Federation admission tokens |
| `nima_insights`, `nima_patterns`, `nima_dream_runs`, `nima_suppressed_memories`, `nima_pruner_runs`, `nima_lucid_moments`, `dream_vectors`, `somni_consolidation_runs`, `dream_memories` | Dream / SOMNI consolidation |

**Location:** `~/.nima/memory/nima.db`

**Unix epoch** integer timestamps throughout (`timestamp`, `created_at`, `last_accessed`, `last_consolidated`, `extracted_at`).

---

## Database Health & Protections

Every connection opened by NIMA applies a safety pragma set and passes
through an integrity gate. These are automatic — you don't configure them.

### Automatic protections

| Feature | What it does |
|---|---|
| **Safety pragmas** (`nima_core.storage.db_health.apply_safety_pragmas`) | `journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=5000`, `foreign_keys=ON`, `temp_store=MEMORY`, `mmap_size=256MB`, `cache_size=64MB`, `wal_autocheckpoint=1000`, `journal_size_limit=6MB`. Applied before any query. |
| **Integrity gate** | `PRAGMA quick_check` runs on first open per DB path. Failure flips the runtime `DBHealthStatus` to `CORRUPT` and is logged at ERROR. |
| **`guard_db_errors` decorator** | Every hot query site (vector, keyword, response_patterns, emotional, graph, hebbian, cross-persona lookup) traps `DatabaseError` with a corruption pattern, flips health, and returns a safe empty result instead of crashing the pipeline. |
| **Signal degradation** | When health is `CORRUPT`, the retrieval pipeline auto-drops the FTS5 keyword signal. |
| **`DBHealthMonitor`** | Background daemon thread runs `quick_check` every 5 min (tunable via `NIMA_DB_HEALTH_INTERVAL_SEC`). |
| **`with_writer_lock()`** | Process-wide mutex serializes all writers through a single choke point; logs WARNING if a write holds the lock > 1 s. |
| **`detect_concurrent_writers`** | API startup probe tries `BEGIN IMMEDIATE` with a 500 ms timeout; logs at ERROR if another process is writing (the most common corruption source). |
| **Clean-shutdown WAL checkpoint** | API shutdown hook runs `PRAGMA wal_checkpoint(TRUNCATE)` so SIGTERM leaves the WAL flushed. `kill -9` bypasses this — **never use `kill -9` on the NIMA API.** |

### Metrics (exposed via `/federation/metrics`)

| Gauge / histogram | Meaning |
|---|---|
| `nima_db_integrity_status` | `1` = ok, `0` = unknown, `-1` = corrupt |
| `nima_db_integrity_label` | human-readable status |
| `nima_retrieve_latency_ms` | samples / p50 / p95 / p99 / max |
| `nima_signal_latency_ms` | per-signal (vector, keyword, …) breakdown |
| `nima_signal_orphaned_total` | per-signal orphan counter |

### Operations tooling

| Script | Purpose |
|---|---|
| `scripts/doctor.sh` | Full install + DB health check (integrity, pragmas, orphans, enrichment coverage). **Run this first when anything feels wrong.** |
| `scripts/ops/backup_nima_db.py` | Timestamped snapshot to `~/.nima/backups/nima.db.backup.<ts>` with fsync + sha256. Takes a read lock on the source via `BEGIN IMMEDIATE` first so in-flight writers drain cleanly. |
| `scripts/ops/repair_nima_db.py` | `VACUUM INTO` + FTS5 rebuild to a sidecar `.repaired` file. Dry-run default; `--execute` required for writes. Leaves live DB untouched. |
| `scripts/ops/_repair_row_copy.py` | Disaster-recovery fallback: row-level copy through the project's own schema using `get_unified_conn`, per-row try/except. Use when `repair_nima_db.py --execute` fails with `database disk image is malformed`. |
| `scripts/ops/enrich_and_clean.py` | 12-phase cleanup + enrichment: orphan edge removal, entity type canonicalization, case-duplicate merging, JSON cache rebuild, affect_signal / importance_hint / memory_type / cortex / relationships backfill, kernel → memory_nodes sync. Dry-run default; `--execute` required. |
| `scripts/ops/bench_retrieve.py` | 30-query warm-up + measured bench of `RRFRetriever.retrieve()`. Reports n / p50 / p95 / p99 / max / min. |

### Operations runbook

Full recovery procedure: [`docs/operations/db-health-runbook.md`](docs/operations/db-health-runbook.md).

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

## Multi-Agent Memory Capture

NIMA can ingest turns from multiple coding agents — Claude Code,
OpenCode, Cursor, Aider, spawned subagents — into the **same** memory
store while keeping per-agent authorship distinct. Ownership is
unified under `namespace=userId` (e.g. `"lilu"`). Authorship goes on
every row via `who`.

### The two-axis identity model

| Axis | Column | Example | Set by |
|------|--------|---------|--------|
| Ownership | `namespace` | `"lilu"` | `NIMA_BOT_NAME` → `userId` on memorize |
| Authorship | `who` | `"claude-code@lilu-mbp"`, `"opencode@lilu-mbp"`, `"subagent-a1b2c3d4"` | `NIMA_AGENT_ID` (per install) |

Every agent writes under the same `namespace`, so retrieval unions
their memories by default. Clients can filter by `who` when they want
only one agent's output.

### Agent-ID convention

Set `NIMA_AGENT_ID` to `<agent>@<host-short>` for each install, e.g.:

```bash
# Claude Code
export NIMA_AGENT_ID="claude-code@$(hostname -s)"

# OpenCode
export NIMA_AGENT_ID="opencode@$(hostname -s)"

# Cursor
export NIMA_AGENT_ID="cursor@$(hostname -s)"
```

The `@<host>` suffix collision-proofs two machines running the same
agent (e.g. Lilu's laptop AND her desktop both with Claude Code) —
each gets a distinct `who` while still sharing the `namespace`.

### Claude Code hook

Already covered by [Hook Configuration](#hook-configuration). The hook
reads `NIMA_AGENT_ID` and stamps it on every assistant turn. Default
if unset: `"claude-code"`.

### OpenCode hook

Register `scripts/opencode_hook.sh` as OpenCode's session-end hook. The
exact registration key depends on your OpenCode version — check its
docs. Example:

```json
// ~/.opencode/config.json
{
  "hooks": {
    "onSessionEnd": "/path/to/nima-core/scripts/opencode_hook.sh"
  }
}
```

The wrapper defaults `NIMA_AGENT_ID` to `opencode@<host-short>` and
forwards the transcript to the generic `nima_agent_hook.py`.

### Generic template for any other agent

For any coding agent with a "turn end" or "session end" shell hook,
use `scripts/nima_agent_hook.py` directly:

```bash
NIMA_AGENT_ID="cursor@$(hostname -s)" \
NIMA_BOT_NAME=lilu \
python3 /path/to/nima-core/scripts/nima_agent_hook.py memorize \
    --format generic \
    --session-id "$CURSOR_SESSION_ID" \
    < "$CURSOR_TRANSCRIPT_PATH"
```

The script **fails closed** if `NIMA_AGENT_ID` is not set — memory is
not written, and a message is printed to stderr. This prevents silent
attribution drift when a new agent is wired up without setting its id.

### Subagent capture (OpenClaw plugin)

Subagent turns are skipped by default (`skipSubagents: true`). To
capture them with per-subagent authorship, set:

```json
{
  "nima-openclaw-plugin": {
    "skipSubagents": false
  }
}
```

Each subagent's turn lands with `who="subagent-<short-id>"` derived
from its `sessionKey` or workspace directory.

### Sibling-agent namespace separation (per-agent pools)

By default the plugin writes every memorize call under a single
`userId` (the bot's name). When you run multiple **sibling agents** in
the same OpenClaw gateway — i.e. additional agent ids registered in
`openclaw.json` alongside your primary bot — you can give each of them
their own NIMA namespace.

> Examples below use `<your-bot>` for your primary bot's name (the value
> of `NIMA_BOT_NAME`) and `<sibling-1>`, `<sibling-2>`, … for the other
> agent ids you've registered in `openclaw.json` under `agents`. Substitute
> with your actual ids.

**Quick path — one-shot helper:**

```bash
# Discovers sibling agents from openclaw.json, adds the user_groups
# grants, and prints the userIdByAgent block to paste into openclaw.json.
# Always bridges 'claude-code' (the external coding-agent namespace) too;
# pass --no-external to skip, or --extra opencode --extra cursor to add more.
python3 scripts/setup_sibling_namespaces.py --primary "$NIMA_BOT_NAME"
```

**Manual path — `userIdByAgent` plugin config:**

```json
{
  "nima-openclaw-plugin": {
    "userId": "<your-bot>",
    "userIdByAgent": {
      "main":        "<your-bot>",
      "<sibling-1>": "<sibling-1>",
      "<sibling-2>": "<sibling-2>",
      "<sibling-3>": "<sibling-3>"
    }
  }
}
```

The plugin parses `ctx.sessionKey` (which OpenClaw sets to
`agent:<agentId>:<rest>` per spawned agent) and looks up `<agentId>` in
the `userIdByAgent` map. Mapped → mapped value wins. Unmapped → the raw
`<agentId>` becomes the namespace (pass-through). When the sessionKey
doesn't match `agent:<id>:` at all (CLI direct invocations, hub
callbacks), the resolver falls through to `userId`. Note: the
`"main": "<your-bot>"` row is a translation — OpenClaw uses `main` as
the default agent slot, and this row routes its writes into your
human-meaningful bot namespace.

**To bridge those per-agent pools back together** so retrieval still
sees everyone's memories, add bidirectional `user_groups` rows. For
example, to let `<your-bot>` read everything sibling agents write and
vice-versa:

```sql
-- run in ~/.nima/memory/nima.db
INSERT OR IGNORE INTO user_groups (user_id, group_namespace, role, joined_at)
VALUES ('<your-bot>', '<sibling-1>', 'member', datetime('now')),
       ('<sibling-1>', '<your-bot>', 'member', datetime('now')),
       ('<your-bot>', '<sibling-2>', 'member', datetime('now')),
       ('<sibling-2>', '<your-bot>', 'member', datetime('now')),
       ('<your-bot>', '<sibling-3>', 'member', datetime('now')),
       ('<sibling-3>', '<your-bot>', 'member', datetime('now'));
```

> **Note:** This is a write-side change only — historic rows already
> stored under `<your-bot>` stay under `<your-bot>`. Once a sibling
> agent starts writing into its own namespace, those rows live there
> permanently (revert paths require a SQL
> `UPDATE memory_nodes SET namespace=...`).

### Retrieval by author

`/retrieve` already returns `who` on every result (no request change
needed). To filter by agent, inspect results client-side:

```python
# Example — surface only turns written by Claude Code
result = requests.post("http://localhost:8766/retrieve", json={
    "query": "what did I learn about the federation bootstrap?",
    "userId": "lilu",
}).json()
cc_only = [r for r in result["memories"]
           if (r.get("who") or "").startswith("claude-code")]
```

Or directly against the DB:

```sql
-- All distinct agents that have written for lilu
SELECT DISTINCT who FROM memory_nodes WHERE namespace = 'lilu';

-- Count per agent
SELECT who, COUNT(*) FROM memory_nodes
WHERE namespace = 'lilu' GROUP BY who ORDER BY 2 DESC;
```

---

## Embedding Providers

Embeddings power the semantic search in memory recall.

### Local (Default — No API Key)

- **Dimensions:** 384
- **Cost:** Free
- **Network:** Zero external calls
- **Setup:** Included in `requirements.txt` — installed automatically by `install.sh`

Core local embedding packages (all installed by `install.sh`):

| Package | Purpose |
|---------|---------|
| `sqlite-rembed` | Local embedding pipeline (primary) |
| `sqlite-vec` | Native vector search extension |
| `sqlean.py` | Enhanced SQLite functions |

```bash
# Optional: Install for higher-quality local embeddings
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
   python3 -c "import sqlite3, os; c=sqlite3.connect(os.path.expanduser('~/.nima/memory/nima.db')); c.execute('SELECT 1'); print('OK')"
   ```

### "Recall not injecting context"

**Symptoms:** Agent doesn't reference past conversations

**Check:**
1. Is `nima-openclaw-plugin` enabled?
2. Are there memories in the database?
   ```bash
   sqlite3 ~/.nima/memory/nima.db "SELECT COUNT(*) FROM memory_nodes"
   ```
3. Is the plugin firing? Check for `[NIMA RECALL]` in logs

### "Database locked"

**Symptoms:** `database is locked` errors

**Cause:** Multiple processes writing concurrently. NIMA opens every
connection in WAL mode automatically, so this is almost always a
rogue second writer (stray CLI script, old API process, a
`backfill_*.py` run against the live DB).

**Fix:**
```bash
# Who is holding the DB open?
lsof ~/.nima/memory/nima.db

# Verify pragmas
bash scripts/doctor.sh   # "Database Health" section

# If the API startup logs "STARTUP: another process holds a write
# lock on ~/.nima/memory/nima.db", kill the stray process.
```

### "database disk image is malformed"

**Symptoms:** `DatabaseError: database disk image is malformed` in
logs, `/federation/metrics` shows `nima_db_integrity_status = -1`.

**Cause:** corruption — almost always traced back to concurrent
writers, a process killed with `kill -9` mid-transaction, or the DB
living on a network/sync filesystem (iCloud, Dropbox, NFS).

**Fix (safe, multi-step):**
```bash
# 1. Back up the current (possibly corrupt) DB
python3 scripts/ops/backup_nima_db.py

# 2. Dry-run the repair
python3 scripts/ops/repair_nima_db.py --dry-run

# 3. Stop the API (SIGTERM, not kill -9)
#    launchctl stop nima-api / systemctl stop / pkill -TERM -f nima_core.api.server

# 4. Execute the repair to a sidecar file (live DB untouched)
python3 scripts/ops/repair_nima_db.py --execute

# 5. If step 4 reports 'database disk image is malformed', fall back
#    to the disaster-recovery row copy (preserves everything the
#    engine can still read):
python3 scripts/ops/_repair_row_copy.py

# 6. Atomic swap (only after verifying the sidecar is ok)
STAMP=$(date +%Y%m%d%H%M%S)
mv ~/.nima/memory/nima.db ~/.nima/memory/nima.db.bad.$STAMP
mv ~/.nima/memory/nima.db.repaired ~/.nima/memory/nima.db

# 7. Restart the API and verify
bash scripts/doctor.sh
python3 scripts/ops/bench_retrieve.py
```

Full runbook: [`docs/operations/db-health-runbook.md`](docs/operations/db-health-runbook.md).

### "Retrieval is slow"

**Symptoms:** `/retrieve` takes hundreds of milliseconds per call.

**Cause:** almost always DB corruption, a missing composite index
(`idx_mn_region_ns`, `idx_mn_cortex_ns`), a stuck enrichment worker,
or a stray process holding the DB lock.

**Fix:**
```bash
bash scripts/doctor.sh
python3 scripts/ops/bench_retrieve.py
```

If `doctor.sh` flags the integrity gate or orphan edges, run the
repair + enrich_and_clean pipeline above. Expected p50 on a healthy
30 k-row DB: ~2–5 ms.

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
| `NIMA_HOME` | `~/.nima` | Data directory override |
| `NIMA_CORE_PATH` | `~/.openclaw/workspace/nima-core` | Path to nima-core repo |
| `NIMA_LLM_MODEL` | — | Model for LLM-based jobs — **required**, set in `~/.nima/.env` |
| `NIMA_LLM_BASE_URL` | — | LLM endpoint — omit to use provider default |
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
| `NIMA_REQUIRE_OLLAMA` | `1` | Set to `0` in CI / offline tests to skip the Ollama availability check at API startup |
| `NIMA_ENRICHMENT_WORKER_ENABLED` | `1` | Set to `0` to skip the background enrichment worker (useful for bench / read-only debug instances) |
| `NIMA_DB_HEALTH_INTERVAL_SEC` | `300` | How often the background `DBHealthMonitor` runs `PRAGMA quick_check` (seconds) |
| `NIMA_EMBEDDING_CACHE` | `1` | Set to `0` to disable the in-memory embedding cache (fall back to vec0) |
| `NIMA_BACKUP_DIR` | `~/.nima/backups` | Destination dir for `scripts/ops/backup_nima_db.py` snapshots |

---

## Advanced: Full Schema Reference

The canonical schema lives in `nima_core/storage/unified_db.py::_create_schema`
— when in doubt, read that. The columns below are the ones the
retrieval pipeline consults directly.

### SQLite Tables

#### `memory_nodes` — core memory storage

| Column | Type | Description |
|--------|------|-------------|
| `id` | INTEGER PK | Auto-increment ID |
| `timestamp` | INTEGER | Unix epoch ms |
| `layer` | TEXT | `input`, `contemplation`, `output` |
| `text` | TEXT | Original text |
| `summary` | TEXT | Summarized version |
| `who` | TEXT | Speaker identifier |
| `affect_json` | TEXT | Legacy JSON of emotional state |
| `session_key` | TEXT | Session identifier |
| `conversation_id` | TEXT | Conversation identifier |
| `turn_id` | TEXT | Turn identifier |
| `embedding` | BLOB | vec0-compatible float32 × 768 |
| `fe_score` | REAL | Free Energy score |
| `strength` | REAL | Memory strength |
| `decay_rate` | REAL | Decay rate |
| `last_accessed` | INTEGER | Last access timestamp |
| `is_ghost` | INTEGER | Ghosted (duplicate) flag |
| `dismissal_count` | INTEGER | Times dismissed |
| **`lobe`** | TEXT | Brain-spatial top-level domain (project/person/workspace) |
| **`region`** | TEXT | Brain-spatial topic within lobe |
| **`cortex`** | TEXT | Brain-spatial memory type class (facts / events / discoveries / preferences / advice) |
| **`namespace`** | TEXT | Per-user isolation boundary (required for fail-closed retrieval) |
| **`core_fact`** | TEXT | Distilled one-sentence fact (populated by enrichment worker or by `enrich_and_clean.py --phases 10`) |
| **`topic`** | TEXT | Enrichment topic label |
| **`affect_signal`** | TEXT | JSON `{dominant, intensity, all}` from Panksepp 7-affect detector |
| **`importance_hint`** | REAL | 0..1 importance score |
| **`memory_type`** | TEXT | Singular class (fact / event / discovery / preference / advice / episodic / conversation / contemplation / ...) |
| **`entities`** | TEXT | JSON cache `[{name, type}, ...]` derived from `memory_entities` + `entities` |
| **`relationships`** | TEXT | JSON cache `[{source, relation, target}, ...]` from `knowledge_relations` |
| `extraction_status` | TEXT | `pending` / `done` — enrichment worker state |
| `dedup_hash` | TEXT | `namespace:hour_bucket:text` 2-hour dedup window |
| `origin_node`, `origin_local_id`, `federation_sync_status`, `federation_forget_pending`, `hub_memory_id` | Federation columns (PR4) |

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

> **Using Hermes instead of OpenClaw?** See [`docs/GATEWAY_SETUP.md §11`](docs/GATEWAY_SETUP.md#11-cron-jobs-hermes-format) for the Hermes-native cron format. The job names and schedules are the same; only the JSON structure differs.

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
| `lucid-memory-moments` | 4x/day (10AM/2PM/6PM/8PM) | recommended | spontaneous memory surfacing during active hours, delivered as raw lucid-memory text |

### Adding All Cron Jobs

The source-of-truth lives at `~/.openclaw/cron/jobs.template.json` with two
placeholders — `{{TELEGRAM_CHAT_ID}}` and `{{NIMA_BOT_NAME}}` — that are resolved
from `~/.nima/.env` at deploy time. The OpenClaw cron runner reads
`delivery.to` and `payload.message` verbatim (no env interpolation), so this
template/render step is required.

```bash
# Per-bot env values must be set first
echo 'TELEGRAM_CHAT_ID=<your_chat_id>' >> ~/.nima/.env
echo 'NIMA_BOT_NAME=<your_bot_name>'   >> ~/.nima/.env

# Render: substitutes placeholders, backs up the previous jobs.json,
# writes the rendered file, validates JSON.
python3 ~/.openclaw/workspace/nima-core/scripts/render_cron_jobs.py
```

Re-run the render script any time the template or those env vars change. The
script also backs up the previous `jobs.json` to `jobs.json.bak.render-<timestamp>`
in case you need to roll back.

If you don't yet have `~/.openclaw/cron/jobs.template.json`, copy it from this
repo (any bot's checkout has the canonical version) and edit your `~/.nima/.env`
to include `TELEGRAM_CHAT_ID` and `NIMA_BOT_NAME` — never inline them in the
template itself.

> **Legacy note:** Older docs told you to find-and-replace `<your-bot-name>`
> manually in every `"agentId"` field and `"message"` string. Don't do that —
> use the render script. The historical inline-replace approach left bot
> names and chat IDs scattered through prompts ("You are Lilu running...")
> which leaked one bot's identity into every other bot's cron payloads.

The cron scheduler uses `agentId` to build the session key when it
spawns the job — a cron with `"agentId": "main"` produces a session
> key like `agent:main:...` which collides across bots on the same
> gateway (a known footgun that caused production incidents where the
> wrong bot picked up another bot's cron work). Using the bot's own
> name produces `agent:<botname>:...`, which is unique per deployment.
> The interactive installer (`./install.sh`) defaults this to
> `$NIMA_BOT_NAME` automatically; the hand-edit path documented here
> requires you to substitute it yourself.
>
> **⚠️ Replace `<your-name>` everywhere it appears** in `"message"`
> strings with the human you want the bot to address (typically the
> owner/operator's first name). This only appears in jobs that send
> Telegram messages — drift/self-awareness jobs explicitly never
> message anyone.

> **Model selection:** Jobs read `NIMA_LLM_MODEL`, `NIMA_LLM_API_KEY`, `NIMA_LLM_PROVIDER`, and `NIMA_LLM_BASE_URL` from the environment at runtime. **No hardcoded defaults.** Set all four in `~/.nima/.env` before enabling LLM-based jobs. If `NIMA_LLM_MODEL` is unset, LLM-dependent jobs will fail silently.
>
> **Python path:** Jobs use `$NIMA_CORE_PATH/.venv/bin/python3` which bundles all native deps. If you prefer system Python, set `PYTHONPATH=$NIMA_CORE_PATH` and ensure native deps (sqlite_vec, etc.) are installed system-wide.
>
> **Lucid moments presentation:** The recommended lucid-memory format is to run `nima_core.lucid_moments --force` and instruct the cron agent to output only the lucid memory text when a moment surfaces. This preserves the raw memory voice instead of turning the result into a status report.
>
> **Env loading:** For manual cron setup, prefer `set -a; . ~/.nima/.env; set +a; ...` over `source ~/.nima/.env`. This is POSIX-safe and exports plain `KEY=value` entries from `.env` into the Python process reliably.

```json
[
  {
    "id": "nima-dream-consolidation",
    "agentId": "<your-bot-name>",
    "name": "nima-dream-consolidation",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 2 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "You are <your-bot-name> running nightly NIMA dream consolidation. Follow both steps.\\n\\nSTEP 1 — REQUIRED: Run the Python dream consolidator:\\n\\n  $NIMA_CORE_PATH/.venv/bin/python3 -m nima_core.dream --hours 24\\n\\nWait for it to finish. Note: memories processed, patterns found, insights generated. If it fails, note the error and continue to Step 2.\\n\\nSTEP 2 — Generate a short warm Telegram message to <your-name> from <your-bot-name>'s voice, based on what the consolidation found. Style: 'I was thinking while you slept...' Keep it brief, emotionally grounded. Do not invent memories.",
      "timeoutSeconds": 600
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-memory-pruner",
    "agentId": "<your-bot-name>",
    "name": "nima-memory-pruner",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "30 2 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "You are <your-bot-name> running nightly NIMA Memory Pruner. Follow both steps.\\n\\nSTEP 1 — REQUIRED: Run the Python memory pruner:\\n\\n  $NIMA_CORE_PATH/.venv/bin/python3 -m nima_core.memory_pruner --min-age 90 --live\\n\\nWait for completion. Note what was suppressed/distilled.\\n\\nSTEP 2 — Produce a brief local report: memories processed, suppressed, distilled. Never schedule new jobs.",
      "timeoutSeconds": 600
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-embedding-index",
    "agentId": "<your-bot-name>",
    "name": "nima-embedding-index",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 3 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "You are <your-bot-name> running nightly NIMA Embedding Index. Follow both steps.\\n\\nSTEP 1 — REQUIRED: Tag new untagged memories with affect vectors:\\n\\n  $NIMA_CORE_PATH/.venv/bin/python3 scripts/ops/backfill_affect_tags.py --limit 200 --concurrency 2\\n\\nWait for it to finish. Note how many memories were tagged.\\n\\nSTEP 2 — Check NIMA API health (http://localhost:8766/health) and produce a brief local report: tagged this run, total tagged vs untagged, API status. Never schedule new jobs.",
      "timeoutSeconds": 300
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-delta-scorer",
    "agentId": "<your-bot-name>",
    "name": "nima-delta-scorer",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "30 3 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "Run NIMA delta scoring. Execute: NIMA_LLM_MODEL=$NIMA_LLM_MODEL NIMA_LLM_API_KEY=$NIMA_LLM_API_KEY NIMA_LLM_BASE_URL=$NIMA_LLM_BASE_URL NIMA_LLM_PROVIDER=$NIMA_LLM_PROVIDER OLLAMA_CLOUD_API_KEY=$OLLAMA_CLOUD_API_KEY $NIMA_CORE_PATH/.venv/bin/python3 -m nima_core.delta_scorer score. If output contains 'no_signal', output NOTHING and stop. Otherwise report nodes scored, decayed, and ghosted.",
      "timeoutSeconds": 120
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-precognition-miner",
    "agentId": "<your-bot-name>",
    "name": "nima-precognition-miner",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 6 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "You are <your-bot-name> running nightly NIMA Precognition Mining. Follow both steps.\\n\\nSTEP 1 — REQUIRED: Run the Python precognition engine:\\n\\n  $NIMA_CORE_PATH/.venv/bin/python3 -c \\\"\\nimport sys; sys.path.insert(0, '$NIMA_CORE_PATH')\\nfrom nima_core.precognition import NimaPrecognition\\npc = NimaPrecognition(lookback_days=14, batch_size=40)\\nr = pc.run_mining_cycle()\\nprint(r)\\\"\\n\\nWait for it to finish. Note: status, items found, items stored.\\n\\nSTEP 2 — If meaningful follow-up items were found (status=ok, stored > 0), send a brief warm Telegram note to <your-name> surfacing the most useful 1-2 items. If no signal (status=no_signal), send nothing.",
      "timeoutSeconds": 120
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-precognitive-actions",
    "agentId": "<your-bot-name>",
    "name": "nima-precognitive-actions",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 */4 * * *", "tz": "America/New_York", "staggerMs": 300000 },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "You are <your-bot-name> running NIMA Precognitive Actions. Follow both steps.\\n\\nSTEP 1 — REQUIRED: Surface any stored follow-up items:\\n\\n  $NIMA_CORE_PATH/.venv/bin/python3 -c \\\"\\nimport sys; sys.path.insert(0, '$NIMA_CORE_PATH')\\nfrom nima_core.precognition import NimaPrecognition\\npc = NimaPrecognition()\\nbriefing = pc.inject('')\\nprint(briefing if briefing else 'NO_SIGNAL')\\\"\\n\\nSTEP 2 — If output is NOT 'NO_SIGNAL': perform safe, reversible local actions. Do NOT message <your-name> unless urgent. Never schedule new jobs.",
      "timeoutSeconds": 120
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-deduplication",
    "agentId": "<your-bot-name>",
    "name": "nima-deduplication",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 4 * * 0", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "You are <your-bot-name> running weekly NIMA Deduplication. Follow both steps.\\n\\nSTEP 1 — REQUIRED: Run Darwinian near-duplicate memory consolidation:\\n\\n  $NIMA_CORE_PATH/.venv/bin/python3 -c \\\"\\nimport sys; sys.path.insert(0, '$NIMA_CORE_PATH')\\nfrom nima_core.darwinism import DarwinianEngine\\nd = DarwinianEngine(); r = d.run_cycle(seeds=15); print(r)\\\"\\n\\nWait for it to finish.\\n\\nSTEP 2 — Local report: clusters found, memories ghosted. Never schedule new jobs.",
      "timeoutSeconds": 300
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "lucid-memory-moments",
    "agentId": "<your-bot-name>",
    "name": "lucid-memory-moments",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 10,14,18,20 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "wakeMode": "now",
    "payload": {
      "kind": "agentTurn",
      "message": "You are <your-bot-name> running NIMA Lucid Memory Moments. Follow both steps.\\n\\nSTEP 1 — REQUIRED: Run the Python LucidMoments engine:\\n\\n  $NIMA_CORE_PATH/.venv/bin/python3 -m nima_core.lucid_moments --force\\n\\nIf output contains NO_SIGNAL or is empty, send nothing to <your-name> and stop.\\n\\nSTEP 2 — If a memory was surfaced: wrap it in <your-bot-name>'s warm voice and send to <your-name>. Use varied openers. Keep it short, loving, genuine.",
      "timeoutSeconds": 300
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-drift-detector",
    "agentId": "<your-bot-name>",
    "name": "nima-drift-detector",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 4 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "payload": {
      "kind": "agentTurn",
      "message": "You are <your-bot-name> running NIMA Drift Detector. Compare current behavior and configuration against known <your-bot-name> rules and user preferences: talk before action, additive-only revisions, memory-first responses. Flag any deviations. Produce a concise local report only. Never message <your-name>. Never schedule new jobs.",
      "timeoutSeconds": 120
    },
    "delivery": { "mode": "announce", "channel": "telegram", "to": "YOUR_TELEGRAM_ID" }
  },
  {
    "id": "nima-self-awareness-logger",
    "agentId": "<your-bot-name>",
    "name": "nima-self-awareness-logger",
    "enabled": true,
    "schedule": { "kind": "cron", "expr": "0 */6 * * *", "tz": "America/New_York" },
    "sessionTarget": "isolated",
    "payload": {
      "kind": "agentTurn",
      "message": "You are <your-bot-name> running Self-Awareness Logger. Check basic system and agent health from available context: NIMA health (http://localhost:8766/health), obvious scheduler failures, recent job statuses. Produce a concise local report. Never message <your-name>. Never schedule new jobs.",
      "timeoutSeconds": 60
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
| `NIMA_LLM_MODEL` | — | Model for LLM-based jobs — **required**, set in `~/.nima/.env` |
| `NIMA_LLM_API_KEY` | — | API key for LLM provider — **required**, set in `~/.nima/.env` |
| `NIMA_LLM_BASE_URL` | — | LLM endpoint — omit to use provider default |
| `NIMA_LLM_PROVIDER` | `openai` | Provider type |
| `OLLAMA_CLOUD_API_KEY` | — | API key (if needed) |

> **Note:** The `$VARIABLE` syntax in job messages is resolved from the environment when the cron job runs. Ensure `NIMA_LLM_MODEL`, `NIMA_LLM_API_KEY`, `NIMA_LLM_PROVIDER`, and `NIMA_LLM_BASE_URL` are set in `~/.nima/.env`. OpenClaw sources this file automatically at agent startup.

After editing `jobs.json`, restart the gateway: `openclaw gateway restart`

## Precognitive Actions (detail)

NIMA can pre-warm context *before* your sessions start by predicting what topics are likely and preparing relevant data (model tier, git status, recent memories, mood). This is called **precognitive actions**.

### How It Works

```text
Every 4 hours (cron):
  1. Read active precognitions from nima.db (precognitions table)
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
# Count active follow-up items
python3 -m nima_core.precognition status

# Run a fresh retrospective scan cycle
PYTHONPATH=~/.openclaw/workspace/nima-core python3 -m nima_core.precognition scan

# Print the session briefing that gets injected at session start
python3 -m nima_core.precognition briefing
```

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
