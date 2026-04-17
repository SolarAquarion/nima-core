# NIMA Core Quickstart

## Install NIMA

```bash
# Clone and install
git clone https://github.com/lilubot/nima-core.git ~/.openclaw/workspace/nima-core
cd ~/.openclaw/workspace/nima-core
./install.sh
```

## Install the OpenClaw Plugin

```bash
# Copy unified plugin to extensions
cp -r nima-openclaw-plugin ~/.openclaw/extensions/
```

## Configure OpenClaw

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
        "identityName": "your_bot_name",
        "baseline": "guardian",
        "affectEnabled": true,
        "topK": 7,
        "retrieveMethod": "hebbian_rrf"
      }
    }
  }
}
```

## Start the NIMA API Server

```bash
# In one terminal
python -m nima_core.api.server

# Or with specific host/port
python -m nima_core.api.server --host 0.0.0.0 --port 8766
```

## Restart OpenClaw

```bash
openclaw gateway restart
```

## Verify Installation

```bash
# Full install + database health check
./scripts/doctor.sh
# Expect: "🩺 Database Health" section shows integrity=ok, WAL mode,
# no orphan edges, ~99% enrichment coverage on core_fact / entities /
# memory_type / cortex / affect_signal.

# Bench retrieval latency (expect p50 ~2-10 ms on a healthy 30k row DB)
python3 scripts/ops/bench_retrieve.py

# Test memory capture
curl -X POST http://localhost:8766/memorize \
  -H "Content-Type: application/json" \
  -d '{"text": "Test memory", "userId": "test"}'

# Test recall
curl -X POST http://localhost:8766/retrieve \
  -H "Content-Type: application/json" \
  -d '{"query": "test", "userId": "test", "topK": 5}'
```

## If something looks wrong

Run the doctor first — it surfaces most issues automatically:

```bash
./scripts/doctor.sh
```

Common fixes (details in [INSTALL.md](./INSTALL.md#troubleshooting)):

- **DB corruption** (`nima_db_integrity_status=-1`):
  back up → dry-run repair → execute → atomic swap.
  See [`docs/operations/db-health-runbook.md`](docs/operations/db-health-runbook.md).
- **Orphan edges or low enrichment coverage**:
  `python3 scripts/ops/enrich_and_clean.py --dry-run` then `--execute`.
- **Retrieval slow**: almost always corruption or a missing composite index.
  `bash scripts/doctor.sh` will tell you which.

## Optional: Install Enhanced Extensions

```bash
# For better vector search performance
pip install faiss-cpu

# For cloud embeddings (optional)
pip install voyageai
```

## Done!

Your bot now has persistent memory with:
- **Memory capture** on every message
- **Semantic retrieval** before responses
- **Panksepp 7-affect** emotional tracking
- **SOMNI dream consolidation** (nightly)

## Next: Add Coding Agent Memory

Connect Claude Code and OpenCode to NIMA:

- **[Claude Code](docs/CLAUDE_CODE_HOOKS.md)** — Native hooks for automatic per-turn persistence
- **[OpenCode](docs/OPENCODE_INTEGRATION.md)** — MCP tools for manual memory operations
- **[All Agents](docs/AGENT_INTEGRATION.md)** — Comparison and setup guide

See [README.md](./README.md) for full configuration options.
