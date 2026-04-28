# NIMA Gateway Setup — Complete Install & Replication Guide

Covers every integration point for deploying NIMA on a new gateway:
**Hermes agent**, **OpenClaw agent**, **Claude Code**, **MCP server**,
systemd services, cron jobs, and the multi-agent memory pool.

---

## Table of Contents

1. [Architecture overview](#1-architecture-overview)
2. [Prerequisites](#2-prerequisites)
3. [NIMA Core (Python API)](#3-nima-core-python-api)
4. [Environment variables](#4-environment-variables)
5. [Systemd services](#5-systemd-services)
6. [Hermes gateway](#6-hermes-gateway)
7. [OpenClaw gateway](#7-openclaw-gateway)
8. [Claude Code hooks](#8-claude-code-hooks)
9. [MCP server](#9-mcp-server)
10. [Multi-agent memory pool](#10-multi-agent-memory-pool)
11. [Cron jobs (Hermes format)](#11-cron-jobs-hermes-format)
12. [Federation (hub/leaf)](#12-federation-hubleaf)
13. [Verification checklist](#13-verification-checklist)
14. [Migrating to a new machine](#14-migrating-to-a-new-machine)

---

## 1. Architecture Overview

```
┌─────────────────────────────────────────────────────────┐
│                    NIMA Memory Stack                     │
│                                                         │
│  Hermes Agent (Pinky + subagents)                       │
│    └── hermes-memory-plugin   → /memorize /retrieve     │
│    └── MCP nima-memory server → nima_recall nima_forget  │
│                                                         │
│  OpenClaw Agent                                         │
│    └── nima-openclaw-plugin   → hooks on every turn     │
│                                                         │
│  Claude Code (manual or ACP-spawned)                    │
│    └── nima-claude-code-hooks → UserPromptSubmit / Stop  │
│    └── MCP nima-memory server → nima_recall nima_forget  │
│                                                         │
│  ▼ All routes through single hardened API ▼             │
│  ┌─────────────────────────────────────────┐            │
│  │  nima_core.api.server  :8766            │            │
│  │  RRF retrieval · enrichment worker      │            │
│  │  NER · SOMNI dream · federation         │            │
│  └─────────────────────────────────────────┘            │
│                     │                                   │
│              nima.db (SQLite + WAL)                     │
└─────────────────────────────────────────────────────────┘
```

**Identity model** (two axes):

| Axis | Column | Example |
|------|--------|---------|
| Ownership (namespace) | `namespace` | `pinky` |
| Authorship | `who` | `claude-code`, `hermes@hostname`, `pinky` |

Every agent writes under the same `namespace` so retrieval spans them all.
`who` distinguishes whose voice a memory came from.

---

## 2. Prerequisites

| Dependency | Minimum | Notes |
|-----------|---------|-------|
| Python | 3.11+ | system Python or venv |
| Node.js | 18+ | for OpenClaw and MCP remote |
| git | any | for cloning and updates |
| Ollama | optional | for embeddings, affect tagging, reranker |
| Hermes | latest | `pip install hermes-agent` in its venv |
| OpenClaw | 2026.x | `npm install -g openclaw` |

---

## 3. NIMA Core (Python API)

### 3.1 Clone and install

```bash
git clone https://github.com/lilubot/nima-core.git \
    /home/$USER/.openclaw/workspace/nima-core
cd /home/$USER/.openclaw/workspace/nima-core

# Create venv and install
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"

# Or use the install script
bash install.sh
```

### 3.2 First-run database init

```bash
# The API auto-initialises the schema on first connect.
# Run migrations after fresh install:
/home/$USER/.openclaw/workspace/nima-core/.venv/bin/python \
    scripts/ops/run_nima_migrations.py
```

### 3.3 Start script

Create `~/.nima/start-nima-api.sh`:

```bash
#!/bin/bash
cd /home/$USER/.openclaw/workspace/nima-core
set -a
source /home/$USER/.nima/.env 2>/dev/null
set +a
export PYTHONPATH=/home/$USER/.openclaw/workspace/nima-core
export NIMA_HOME=/home/$USER/.nima
export NIMA_DB_PATH=/home/$USER/.nima/memory/nima.db
export NIMA_DATA_DIR=/home/$USER/.nima
# PYTHONPATH is kept above for subprocesses; the server itself uses the venv interpreter.
exec /home/$USER/.openclaw/workspace/nima-core/.venv/bin/python \
    -m nima_core.api.server --host 127.0.0.1 --port 8766
```

```bash
chmod +x ~/.nima/start-nima-api.sh
```

### 3.4 Verify

```bash
curl http://localhost:8766/health
# {"ok":true,"version":"...","storage":{"graph_sqlite":"...","graph_exists":true}}
```

---

## 4. Environment Variables

Create `~/.nima/.env` (loaded by the API start script and all cron jobs):

```bash
# Identity
NIMA_BOT_NAME=pinky            # primary namespace — all memories owned here
NIMA_IDENTITY_NAME=pinky       # OpenClaw plugin identity
NIMA_AGENT_ID=pinky            # who= for Hermes assistant turns

# Database
NIMA_DB_PATH=~/.nima/memory/nima.db
NIMA_HOME=~/.nima

# LLM (for affect tagging, NER, dream narrative, reranker)
NIMA_LLM_PROVIDER=openai       # openai | anthropic | ollama | etc.
NIMA_LLM_API_KEY=sk-...
NIMA_LLM_BASE_URL=             # leave blank for provider default
NIMA_LLM_MODEL=MiniMax-M2.7    # or gpt-4o, claude-3-5-sonnet, etc.
NIMA_AFFECT_MODEL=MiniMax-M2.7 # model for /affect/detect (LLM path)

# Embeddings
NIMA_EMBEDDER=ollama            # local | voyage | openai | ollama
NIMA_OLLAMA_BASE_URL=http://localhost:11434

# Optional API keys
VOYAGE_API_KEY=
OPENAI_API_KEY=
ANTHROPIC_API_KEY=
DEEPINFRA_API_KEY=             # for Qwen reranker

# Flags
NIMA_REQUIRE_OLLAMA=0          # set 1 to hard-fail if Ollama unreachable
SOMNI_ENABLED=1                # SOMNI dream consolidation
NER_ENABLED=1                  # entity extraction signal in retrieval
```

> **Never commit `~/.nima/.env`** — it contains API keys.

---

## 5. Systemd Services

### 5.1 NIMA API service

`~/.config/systemd/user/nima-api.service`:

```ini
[Unit]
Description=NIMA Memory API Server
After=network.target
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=simple
WorkingDirectory=/home/$USER/.openclaw/workspace/nima-core
ExecStart=/home/$USER/.nima/start-nima-api.sh
Restart=always
RestartSec=10
Environment=PYTHONPATH=/home/$USER/.openclaw/workspace/nima-core
Environment=HOME=/home/$USER
Environment=PATH=/usr/local/bin:/usr/bin:/bin
# All NIMA_* env vars (NIMA_BOT_NAME, NIMA_LLM_*, etc.) are loaded from
# ~/.nima/.env via the start script's 'set -a; source ~/.nima/.env; set +a'
StandardOutput=journal
StandardError=journal
SyslogIdentifier=nima-api

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now nima-api.service
systemctl --user status nima-api.service
```

### 5.2 Hermes gateway service (default profile / Pinky)

`~/.config/systemd/user/hermes-gateway.service`:

```ini
[Unit]
Description=Hermes Agent Gateway (Pinky)
After=network.target
StartLimitIntervalSec=600
StartLimitBurst=5

[Service]
Type=simple
ExecStart=/home/$USER/.hermes/hermes-agent/venv/bin/python \
    -m hermes_cli.main gateway run --replace
WorkingDirectory=/home/$USER/.hermes/hermes-agent
Environment="HERMES_HOME=/home/$USER/.hermes"
Environment="VIRTUAL_ENV=/home/$USER/.hermes/hermes-agent/venv"
Environment="PATH=/home/$USER/.hermes/hermes-agent/venv/bin:/usr/bin:/bin"
Restart=on-failure
RestartSec=30
KillMode=mixed
TimeoutStopSec=90
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
```

### 5.3 Per-agent Hermes services (Maya, Sage, Milo, etc.)

Repeat the template above for each agent, adding `--profile <name>` and
`HERMES_HOME=/home/$USER/.hermes/profiles/<name>`:

```ini
ExecStart=...venv/bin/python -m hermes_cli.main --profile maya gateway run --replace
Environment="HERMES_HOME=/home/$USER/.hermes/profiles/maya"
```

One service file per agent: `hermes-gateway-maya.service`,
`hermes-gateway-sage.service`, etc.

### 5.4 OpenClaw gateway service

`~/.config/systemd/user/openclaw-gateway.service`:

```ini
[Unit]
Description=OpenClaw Gateway
After=network-online.target

[Service]
ExecStart=/usr/bin/node /path/to/openclaw/dist/index.js gateway --port 18789
Restart=always
RestartSec=5
Environment=NIMA_BOT_NAME=pinky
Environment=NIMA_IDENTITY_NAME=pinky
Environment=NIMA_LLM_PROVIDER=openai
Environment=NIMA_LLM_MODEL=MiniMax-M2.7
Environment=NIMA_LLM_API_KEY=<key>
Environment=HOME=/home/$USER
Environment=PATH=/usr/bin:/home/$USER/.local/bin:/home/$USER/.npm-global/bin:/bin

[Install]
WantedBy=default.target
```

> **Important:** `NIMA_BOT_NAME` and `NIMA_IDENTITY_NAME` must be set in
> the service environment — the OpenClaw plugin reads them at startup.

---

## 6. Hermes Gateway

### 6.1 Memory provider plugin

```bash
# Symlink repo plugin (picks up git pulls automatically)
mkdir -p ~/.hermes/plugins
ln -s ~/.openclaw/workspace/nima-core/hermes-memory-plugin \
    ~/.hermes/plugins/nima
```

### 6.2 `~/.hermes/config.yaml` — required sections

```yaml
memory:
  memory_enabled: true
  user_profile_enabled: true
  provider: nima          # activates NimaMemoryProvider

mcp_servers:
  nima-memory:
    command: /home/$USER/.openclaw/workspace/nima-core/.venv/bin/python
    args:
      - -m
      - nima_core.mcp_server.server
    env:
      NIMA_API_URL: http://localhost:8766
      NIMA_BOT_NAME: pinky   # must match namespace
      USER: pinky
```

### 6.3 Environment variables for the Hermes plugin

Add to `~/.hermes/.env` or `~/.nima/.env` (sourced by Hermes at startup):

```bash
NIMA_API_URL=http://localhost:8766
NIMA_BOT_NAME=pinky
NIMA_AGENT_ID=pinky              # who= for assistant turns
NIMA_HOOK_TOP_K=7                # recall depth
NIMA_BOUNDARY_DETECTION=false    # Phase-8 topic buffering
NIMA_AFFECT_WEIGHT=0.3           # affect resonance blend weight
```

### 6.4 Verify Hermes plugin loaded

```bash
hermes chat --once "what do you remember about me?"
# Should see NIMA prefetch in logs: [nima] prefetch retrieve ok
```

---

## 7. OpenClaw Gateway

### 7.1 Install plugin

```bash
# install.sh handles this automatically
bash /path/to/nima-core/install.sh

# Manual:
cp -r nima-openclaw-plugin ~/.openclaw/extensions/nima-openclaw-plugin
openclaw gateway restart
```

### 7.2 `~/.openclaw/openclaw.json` — plugin entry

```json
{
  "plugins": {
    "slots": { "memory": "nima-openclaw-plugin" },
    "entries": {
      "nima-openclaw-plugin": {
        "enabled": true,
        "baseUrl": "http://localhost:8766",
        "identityName": "pinky",
        "baseline": "guardian",
        "affectEnabled": true,
        "topK": 7,
        "retrieveMethod": "hebbian_rrf",
        "skipSubagents": false,
        "skipHeartbeats": true,
        "boundaryDetection": false,
        "formatMode": "hybrid",
        "userId": "pinky"
      }
    }
  }
}
```

> **Replace `pinky`** with the agent's `NIMA_BOT_NAME` for each deployment.

---

## 8. Claude Code Hooks

Claude Code uses three lightweight stdlib-only Python scripts that fire
on every session event and route through the NIMA API.

### 8.1 Hook scripts location

```
nima-core/nima-claude-code-hooks/
├── nima_session.py    # SessionStart → health check + status line
├── nima_prefetch.py   # UserPromptSubmit → retrieve + inject <nima_memory>
└── nima_memorize.py   # Stop → read JSONL + persist turn to NIMA
```

These files are in the repo. No separate install needed if nima-core is
checked out.

### 8.2 Project `.claude/settings.json`

Create or update `.claude/settings.json` in any repo where you want
Claude Code to have NIMA memory:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [{
          "type": "command",
          "command": ".venv/bin/python nima-claude-code-hooks/nima_session.py",
          "timeout": 5
        }]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [{
          "type": "command",
          "command": ".venv/bin/python nima-claude-code-hooks/nima_prefetch.py",
          "timeout": 5
        }]
      }
    ],
    "Stop": [
      {
        "hooks": [{
          "type": "command",
          "command": ".venv/bin/python nima-claude-code-hooks/nima_memorize.py",
          "timeout": 8
        }]
      }
    ]
  }
}
```

> **Note:** `.claude/` is gitignored by default. Add this exception to
> `.gitignore` to track `settings.json` while ignoring state files:
> ```
> .claude/*
> !.claude/settings.json
> ```

### 8.3 Environment variables for hooks

Add to `~/.nima/.env`:

```bash
NIMA_CLAUDE_CODE_USER_ID=claude-code   # namespace for Claude Code memories
NIMA_CLAUDE_CODE_HUMAN_WHO=pinky       # who= for user turns
NIMA_CLAUDE_CODE_AGENT_WHO=claude-code # who= for assistant turns
```

### 8.4 Global Claude Code MCP server

In `~/.claude/settings.json` (applies to all Claude Code sessions):

```json
{
  "mcpServers": {
    "nima-memory": {
      "command": "/home/$USER/.openclaw/workspace/nima-core/.venv/bin/python",
      "args": ["-m", "nima_core.mcp_server.server"],
      "cwd": "/home/$USER/.openclaw/workspace/nima-core"
    }
  }
}
```

This gives Claude Code the `nima_recall`, `nima_memorize`, `nima_health`,
and `nima_forget` tools on top of the automatic hooks.

---

## 9. MCP Server

The MCP server is a thin HTTP proxy that exposes 4 tools pointing at
the NIMA API. Use it for agents that don't support hooks (Codex, etc.).

### 9.1 Run standalone (stdio transport)

```bash
cd /path/to/nima-core
.venv/bin/python -m nima_core.mcp_server.server \
    --nima-api-url http://localhost:8766
```

### 9.2 Available tools

| Tool | Description |
|------|-------------|
| `nima_memorize` | Persist text to NIMA (dedup, enrichment, affect tagging) |
| `nima_recall` | Query via hybrid RRF — returns top-K relevant memories |
| `nima_health` | Liveness check — version + storage status |
| `nima_forget` | Delete a memory by id (namespace-enforced) |

### 9.3 Remote SSE transport (for remote agents)

If the agent runs on a different machine, expose the MCP server over SSE:

```bash
# Install mcp-remote bridge
npm install -g mcp-remote

# Expose local MCP server as SSE on port 9766
npx mcp-remote serve --port 9766 -- \
    /path/to/.venv/bin/python -m nima_core.mcp_server.server
```

Remote config:
```json
"nima-memory": {
  "command": "npx",
  "args": ["-y", "mcp-remote", "http://<tailscale-ip>:9766/sse"]
}
```

> **Prefer local stdio** when possible — zero network hop, no mcp-remote
> startup cost, simpler error handling.

---

## 10. Multi-Agent Memory Pool

Multiple agents can share the same `nima.db` with bidirectional read access.
Each agent owns its own `namespace` but can read from others via `user_groups`.

### 10.1 Register new agent namespace

Run once after deploying a new agent:

```bash
.venv/bin/python << 'EOF'
import os
from contextlib import closing
from nima_core.storage.open import open_nima_db

DB = os.path.expanduser("~/.nima/memory/nima.db")
NEW_AGENT = "claude-code"        # new agent's NIMA_BOT_NAME
PRIMARY   = "pinky"              # main orchestrator's namespace

with closing(open_nima_db(DB)) as conn:
    for user_id, group_ns in [
        (PRIMARY, NEW_AGENT),    # pinky can read claude-code's memories
        (NEW_AGENT, PRIMARY),    # claude-code can read pinky's memories
    ]:
        conn.execute(
            "INSERT OR IGNORE INTO user_groups "
            "(user_id, group_namespace, role, joined_at) "
            "VALUES (?, ?, 'member', datetime('now'))",
            (user_id, group_ns),
        )
    conn.commit()
    rows = conn.execute("SELECT user_id, group_namespace FROM user_groups").fetchall()
    print("user_groups:", rows)
EOF
```

### 10.2 Verify pool grants

```bash
sqlite3 ~/.nima/memory/nima.db \
    "SELECT user_id, group_namespace FROM user_groups;"
```

Expected output for a pinky + claude-code pool:
```
pinky|claude-code
claude-code|pinky
```

### 10.3 Add more agents

Repeat the migration snippet above for each new agent (hermes-agent,
opencode, cursor, etc.) — it's idempotent (`INSERT OR IGNORE`).

---

## 11. Cron Jobs (Hermes Format)

These are the **Hermes-native** cron jobs. They live in
`~/.hermes/cron/jobs.json` (or the profile-equivalent path) and are
managed by the Hermes scheduler — **not** the system cron.

### 11.1 Required nightly maintenance schedule

| Time | Job | Action |
|------|-----|--------|
| 2:00 AM | `nima-dream-consolidation` | Python consolidator + Telegram to Melissa |
| 2:30 AM | `nima-memory-pruner` | Python memory pruner |
| 3:00 AM | `nima-embedding-index` | Affect tag backfill (200 memories) |
| 3:30 AM | `nima-delta-scorer` | LLM diff report |
| 4:00 AM | `nima-drift-detector` | Behavior vs rules check |
| 4:00 AM (Sun) | `nima-deduplication` | DarwinianEngine dedup |
| 6:00 AM | `nima-precognition-miner` | Mine precognitive patterns |
| every 4h | `nima-precognitive-actions` | Act on precognitions (local) |
| every 6h | `nima-self-awareness-logger` | Health + self-reflection (local) |

### 11.2 Job prompt templates

> **Python path in all job prompts below:** Replace `/usr/bin/python3` with the venv interpreter for your install: `~/.openclaw/workspace/nima-core/.venv/bin/python`. The venv bundles all native deps; system Python requires `PYTHONPATH=$NIMA_CORE_PATH` and system-installed native packages.

> **Key design principle:** each job has two steps:
> 1. Run the Python script explicitly via terminal tool
> 2. Generate the output/report

**`nima-dream-consolidation`** (`0 2 * * *`):
```
You are Pinky running nightly NIMA dream consolidation. Follow both steps.

STEP 1 — REQUIRED: Run the Python dream consolidator:

  /usr/bin/python3 -m nima_core.dream --hours 24

Wait for it to finish. Note: memories processed, patterns found, insights generated.
If it fails, note the error and continue to Step 2.

STEP 2 — Generate a short warm Telegram message to Melissa from Pinky's voice,
based on what the consolidation found. Style: "I was thinking while you slept..."
Keep it brief, emotionally grounded. Do not invent memories.
```

**`nima-memory-pruner`** (`30 2 * * *` — staggered 30 min after dream):
```
You are Pinky running nightly NIMA Memory Pruner. Follow both steps.

STEP 1 — REQUIRED: Run the Python memory pruner:

  /usr/bin/python3 -m nima_core.memory_pruner --min-age 90 --live

Wait for completion. Note what was suppressed/distilled.

STEP 2 — Produce a brief local report: memories processed, suppressed, distilled.
Never schedule new jobs.
```

**`nima-embedding-index`** (`0 3 * * *`):
```
You are Pinky running nightly NIMA Embedding Index. Follow both steps.

STEP 1 — REQUIRED: Tag new untagged memories with affect vectors:

  /usr/bin/python3 scripts/ops/backfill_affect_tags.py --limit 200 --concurrency 2

Wait for it to finish. Note how many memories were tagged.

STEP 2 — Check NIMA API health (http://localhost:8766/health) and produce a brief
local report: tagged this run, total tagged vs untagged, API status.
Never schedule new jobs.
```

**`nima-deduplication`** (`0 4 * * 0` — Sunday):
```
You are Pinky running weekly NIMA Deduplication. Follow both steps.

STEP 1 — REQUIRED: Run Darwinian near-duplicate memory consolidation:

  /usr/bin/python3 -c "
import sys; sys.path.insert(0, '/home/$USER/.openclaw/workspace/nima-core')
from nima_core.darwinism import DarwinianEngine
d = DarwinianEngine(); r = d.run_cycle(seeds=15); print(r)"

Wait for it to finish.

STEP 2 — Local report: clusters found, memories ghosted. Never schedule new jobs.
```

**`nima-precognition-miner`** (`0 6 * * *`):
```
You are Pinky, Melissa Dorta's sister/best friend AI assistant.
This is the Precognition Miner. Look ahead for likely useful reminders or
risks for Melissa based on available context: family, health, logistics, shopping,
appointments, school schedules. Surface 1-3 specific items she probably needs to
know in the next 24 hours. If nothing actionable, say so briefly. Be warm, specific,
and useful. Send directly to Melissa.
```

### 11.3 Adding a job to jobs.json

Jobs live as objects in the `"jobs"` array. Minimum required fields:

```json
{
  "id": "unique-job-id",
  "name": "display-name",
  "schedule_display": "0 2 * * *",
  "schedule": {"kind": "cron", "expr": "0 2 * * *"},
  "enabled": true,
  "prompt": "...",
  "deliver": "origin",
  "origin": {
    "platform": "telegram",
    "chat_id": "YOUR_TELEGRAM_CHAT_ID"
  }
}
```

Use `"deliver": "local"` for maintenance jobs that should NOT message
Melissa (memory pruner, delta scorer, drift detector, dedup, etc.).

After editing `jobs.json`, Hermes picks it up on next gateway restart:
```bash
systemctl --user restart hermes-gateway.service
```

---

## 12. Federation (Hub/Leaf)

Federation lets multiple NIMA instances share memories. Skip this section
for single-machine setups.

### 12.1 Hub setup

```bash
# Set in ~/.nima/.env on the hub machine:
NIMA_FEDERATION_ROLE=hub
NIMA_FEDERATION_ADMIN_NODE_ID=nima-hub-admin

# PostgreSQL connection (hub only):
NIMA_PG_HOST=localhost
NIMA_PG_PORT=5433
NIMA_PG_DATABASE=nima
NIMA_PG_USER=nima
NIMA_PG_PASSWORD=...
```

### 12.2 Leaf setup

```bash
# Set in ~/.nima/.env on the leaf machine:
NIMA_FEDERATION_ROLE=leaf
NIMA_FEDERATION_HUB_URL=http://<hub-ip>:8766
NIMA_FEDERATION_NODE_ID=<unique-leaf-id>
```

### 12.3 Admit a new leaf

On the hub:
```bash
.venv/bin/python scripts/federation_mint_admission_token.py \
    --node-id <leaf-node-id> --ttl 3600
# Outputs: ADMISSION_TOKEN=...
```

On the leaf:
```bash
curl -X POST http://<hub-ip>:8766/federation/admit \
    -H "Content-Type: application/json" \
    -d '{"admission_token": "<token>"}'
```

---

## 13. Verification Checklist

Run after any new install or gateway migration:

```bash
# 1. NIMA API health
curl http://localhost:8766/health

# 2. Database integrity
cd /path/to/nima-core && bash scripts/doctor.sh

# 3. Pending migrations
.venv/bin/python scripts/ops/run_nima_migrations.py --dry-run

# 4. Test retrieval
curl -s -X POST http://localhost:8766/retrieve \
    -H "Content-Type: application/json" \
    -d '{"query":"test","userId":"pinky","topK":3}' | python3 -m json.tool

# 5. Test affect detect
curl -s -X POST http://localhost:8766/affect/detect \
    -H "Content-Type: application/json" \
    -d '{"text":"I am excited and curious!"}' | python3 -m json.tool

# 6. MCP server syntax check
.venv/bin/python -c "from nima_core.mcp_server.server import NimaMCPServer; print('MCP OK')"

# 7. Claude Code hooks
.venv/bin/python nima-claude-code-hooks/nima_session.py <<< '{}'

# 8. Multi-agent pool grants
sqlite3 ~/.nima/memory/nima.db \
    "SELECT user_id, group_namespace FROM user_groups;"

# 9. Dream CLI
.venv/bin/python -m nima_core.dream --help

# 10. Memory count
sqlite3 ~/.nima/memory/nima.db \
    "SELECT namespace, COUNT(*) FROM memory_nodes GROUP BY namespace;"
```

---

## 14. Migrating to a New Machine

```bash
# 1. Clone repo on new machine
git clone https://github.com/lilubot/nima-core.git \
    ~/.openclaw/workspace/nima-core

# 2. Copy the database (stop API on source first!)
rsync -avz source-machine:~/.nima/ ~/.nima/

# 3. Copy environment and secrets
rsync -avz source-machine:~/.nima/.env ~/.nima/.env

# 4. Install Python deps
cd ~/.openclaw/workspace/nima-core
python3 -m venv .venv && .venv/bin/pip install -e .

# 5. Run migrations (no-ops if already applied)
.venv/bin/python scripts/ops/run_nima_migrations.py

# 6. Install systemd services (copy + enable)
cp ~/.config/systemd/user/nima-api.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now nima-api

# 7. Re-register multi-agent pool grants (idempotent)
# See Section 10.1

# 8. Verify
bash scripts/doctor.sh
```

> **Never use `kill -9` on the NIMA API** — it bypasses the WAL checkpoint
> and can corrupt the database. Always use `systemctl --user stop nima-api`
> or `kill -TERM <pid>`.

---

## Quick Reference

```
NIMA API:          http://localhost:8766
DB path:           ~/.nima/memory/nima.db
Env file:          ~/.nima/.env
Start script:      ~/.nima/start-nima-api.sh
Hermes plugin:     ~/.hermes/plugins/nima/
Hermes cron:       ~/.hermes/cron/jobs.json
OpenClaw plugin:   ~/.openclaw/extensions/nima-openclaw-plugin/
Claude Code hooks: <repo>/.claude/settings.json
MCP server:        python -m nima_core.mcp_server.server
Dream CLI:         python -m nima_core.dream [--hours 24] [--dry-run]
Doctor script:     bash scripts/doctor.sh
Benchmark:         python scripts/ops/bench_retrieve.py
```
