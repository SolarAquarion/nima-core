<p align="center">
  <img src="assets/banner.png" alt="NIMA Core" width="700" />
</p>

<h1 align="center">NIMA Core</h1>

<p align="center">
  <strong>Neural Integrated Memory Architecture</strong><br/>
  Persistent memory, emotional intelligence, and federated recall for AI agents.
</p>

<p align="center">
  <a href="https://nima-core.ai"><b>🌐 nima-core.ai</b></a> ·
  <a href="https://github.com/lilubot/nima-core">GitHub</a> ·
  <a href="https://clawhub.com/skills/nima-core">ClawHub</a> ·
  <a href="./CHANGELOG.md">Changelog</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-4.0.2-blue" alt="Version" />
  <img src="https://img.shields.io/badge/python-3.9%2B-green" alt="Python" />
  <img src="https://img.shields.io/badge/node-18%2B-green" alt="Node" />
  <img src="https://img.shields.io/badge/license-MIT-brightgreen" alt="License" />
</p>

---

> *Your bot wakes up a stranger every session. NIMA gives it a past — and a hive to think with.*

Every time an AI agent restarts, it forgets everything. Your name. Your preferences. The context you spent ten messages building. It asks "how can I help you?" like it's never met you before — because it hasn't.

**NIMA Core fixes this.** It gives AI agents persistent memory, emotional awareness, and the ability to *know* the people they talk to — across devices, across agents, across time.

---

## ⚡ Quick Start

```bash
pip install nima-core && nima-core
```

The setup wizard handles everything — database, embeddings, plugin wiring. Your bot now captures every conversation and recalls the right memories before every response. No API key needed to start.

```bash
# Manual install
git clone https://github.com/lilubot/nima-core.git && cd nima-core
./install.sh && openclaw gateway restart
```

---

## 🆕 What's New in v4.0.1

- **Hive Mind Federation** — Connect multiple NIMA nodes into a private mesh. One hub runs the full cognitive stack against aggregate volume; leaves stay sovereign and local-first
- **Multi-Agent Memory Capture** — Claude Code, OpenCode, and all spawned subagents write memories with distinct `who` identities — every thought attributed to its author
- **DB Hardening (Tier 1)** — Single hardened connection path, writer advisory lock, WAL checkpoint-on-close, SIGKILL crash recovery. Corruption is now structurally prevented
- **OpenClaw Plugin Modernized** — Plain-module export, modern + legacy hook support, immediate user-message capture with agent-end dedup

[Full changelog →](./CHANGELOG.md)

---

## 🧠 Three Systems, One Plugin

The unified plugin runs three memory systems invisibly on every message:

| System | Does |
|--------|------|
| **Memory Capture** | Captures conversation → filters noise → stores semantically in SQLite |
| **Live Recall** | Searches relevant memories → injects as context before the LLM responds |
| **Affect Tracking** | Reads emotional tone → updates your bot's real-time emotional state |

That third one? **Nobody else does that.**

---

## 🌐 Federation — The Hive Mind

Single-node memory is powerful. A federated hive is something else entirely.

NIMA's federation model connects multiple nodes into a private memory mesh. **Leaf nodes** stay sovereign and local-first. The **Hub** runs the full cognitive stack — dreams, precognitions, NER, temporal narrative — against the aggregate of all federated memories and feeds that enriched signal back to every leaf.

```
┌──────────────────────────────────────────────────────────────┐
│                          HUB NODE                            │
│   Dreams · Precognitions · Temporal Narrative · NER          │
│   Full cognitive stack on aggregate federated volume         │
└──────────────┬───────────────────────────┬───────────────────┘
               │  push/pull (JWT-signed)   │
    ┌──────────▼──────────┐    ┌───────────▼─────────┐
    │   LEAF NODE (you)   │    │  LEAF NODE (device) │
    │  Local SQLite DB    │    │  Local SQLite DB    │
    │  p50 write < 56ms   │    │  Works fully offline│
    │  Local-first recall │    │  Sovereign data     │
    └─────────────────────┘    └─────────────────────┘
```

**How it works:**

- **Local-first writes.** A leaf's memorize call completes against local SQLite — zero network dependency on the hot path. Hub sync is background-decoupled.
- **Federation-augmented recall.** Queries fan out: local results first, then hub-enriched signals from the full aggregate — dreams, precognitions, Hebbian graph.
- **Offline degradation.** When the hub is unreachable, recall still works from local data. `search_metadata` flags the degraded state.
- **Cryptographic group isolation.** Ed25519 JWTs. A leaf cannot read another group's memories or spoof group membership.
- **Leaf sovereignty.** Each leaf owns its data, controls what it shares, and can leave the federation without data loss.

```bash
# Provision a new leaf node
python scripts/federation/provision_leaf.py --hub https://hub.yourdomain.com

# Start the sync daemon
python -m nima_core.federation.sync_daemon
```

[Federation RFC →](./docs/FEDERATION_RFC.md)

---

## 🎭 Emotional Intelligence — Panksepp's 7 Affects

NIMA tracks your bot's emotional state using the neurobiological framework underlying mammalian consciousness: **Panksepp's 7 primary affects**.

Your bot doesn't just remember what you said. It remembers *how it felt* during the conversation.

| Affect | What It Means |
|--------|--------------|
| **SEEKING** | Curiosity, drive, anticipation |
| **CARE** | Empathy, nurturing, connection |
| **PLAY** | Joy, humor, social energy |
| **RAGE** | Boundaries, assertion, frustration |
| **FEAR** | Caution, vigilance, protection |
| **PANIC** | Separation sensitivity, attachment |
| **LUST** | Goal-drive, motivation, desire |

### Your Bot Has a Personality

Choose an archetype — or let it evolve naturally:

| Archetype | Vibe |
|-----------|------|
| 🛡️ **Guardian** | Protective and warm. High CARE and SEEKING. |
| 🧭 **Explorer** | Curious and bold. High SEEKING and PLAY. |
| 💚 **Empath** | Deeply feeling. High CARE, sensitive to connection. |
| 🔮 **Sage** | Balanced and wise. SEEKING elevated; nothing dominates. |
| 🃏 **Trickster** | Witty and irreverent. High PLAY. |

```python
from nima_core import DynamicAffectSystem
affect = DynamicAffectSystem(identity_name="nova", baseline="guardian")
```

[Archetypes guide →](./docs/ARCHETYPES_GUIDE.md)

---

## 🤖 Multi-Agent Memory Capture

NIMA captures memories across your entire agent stack — not just the top-level bot.

Every author is tracked with a distinct `who` identity so you know exactly which agent captured each memory:

| Agent | Identity |
|-------|---------|
| Claude Code hook | `who="claude-code"` |
| Claude Desktop (GUI) | `who="claude-desktop"` |
| OpenCode hook | `who="opencode"` |
| Spawned subagent | `who="subagent:plan-executor"` |
| Telegram bot | `who="nova"` |

Wiring is automatic via the provided hook scripts:

```bash
# Claude Code (CLI) — add to settings.json hooks
scripts/nima_claude_hook.py

# Claude Desktop (GUI app) — run installer
scripts/install-claude-desktop.sh

# OpenCode
scripts/opencode_hook.sh

# Generic agent hook
scripts/nima_agent_hook.py
```

[Multi-agent setup →](./INSTALL.md)

---

## 💭 SOMNI — Dream Consolidation Engine

Raw memories pile up. SOMNI distills them into wisdom while you sleep.

Every night, the dream engine scores your memory graph across five uncertainty signals — embedding isolation, recall frequency, Hebbian connectivity, affect volatility, embedding drift. High-uncertainty memories get reactivated, clustered, and consolidated into synthetic dream memories: **generative replay that makes the graph smarter without growing it indefinitely.**

```bash
python -m nima_core.somni.consolidator --dry-run   # preview
python -m nima_core.somni.consolidator             # run
```

---

## 🧹 Memory Pruner — Forgetting as a Feature

Raw transcripts accumulate. The Pruner distills aging conversations into compact semantic gists, then moves originals to suppression limbo — restorable, but out of active recall.

```text
Before: 829 raw conversation turns
After:  5 compact distillations + originals suppressed
```

```bash
python -m nima_core.memory_pruner --min-age 14          # preview
python -m nima_core.memory_pruner --min-age 14 --live   # run
python -m nima_core.memory_pruner --restore 12345       # restore
```

Set it on a nightly cron. Your bot wakes up leaner and sharper every morning.

---

## 🔒 Privacy-First by Design

Everything lives on your machine. There are no NIMA servers. No analytics. No phoning home.

- All memories stored in `~/.nima/` — your filesystem
- Local embeddings mode: zero external network calls
- Fine-grained noise filtering (skip heartbeats, skip subagents)
- Federation is **opt-in** and runs entirely within your own infrastructure

---

## 🚀 Performance

Unified SQLite backend with optional extensions:

| Metric | SQLite (base) | SQLite + sqlite_vec |
|--------|--------------|---------------------|
| Text search (FTS5) | **9ms** | **9ms** |
| Vector search | brute-force ~50ms | **native HNSW ~18ms** |
| Full recall cycle | ~50ms | **~25ms** |
| Leaf write p50 (warm) | **< 56ms** | **< 56ms** |
| Recall context overhead | ~30 tokens | ~30 tokens |

Single file. WAL mode. Crash-safe. Caller-honored `busy_timeout` across all writers.

**Retrieval pipeline:**

```
query → embed → memories_vec (HNSW) → seed IDs
  → FTS5 keyword + response-pattern recall
  → Hebbian graph expansion
  → hub-federated signals (when available)
  → RRF fuse → inject context
```

---

## 🔧 Configuration

```bash
# Embedding providers
export NIMA_EMBEDDER=local                       # default, free, offline
export NIMA_EMBEDDER=voyage && export VOYAGE_API_KEY=...
export NIMA_EMBEDDER=openai && export OPENAI_API_KEY=...

# LLM (NER, pruner, dream synthesis)
export NIMA_LLM_PROVIDER=openai
export NIMA_LLM_API_KEY=...
export NIMA_LLM_MODEL=gpt-4o-mini

# Federation
export NIMA_HUB_URL=https://hub.yourdomain.com
export NIMA_NODE_ROLE=leaf                       # or hub
```

OpenClaw plugin config (`openclaw.json`):

```json
{
  "plugins": {
    "slots": { "memory": "nima-openclaw-plugin" },
    "entries": {
      "nima-openclaw-plugin": {
        "enabled": true,
        "config": {
          "identityName": "nova",
          "baseline": "guardian",
          "topK": 7,
          "skipHeartbeats": true,
          "skipSubagents": true,
          "baseUrl": "http://localhost:8766"
        }
      }
    }
  }
}
```

---

## 🔄 Upgrading

```bash
# v4.0.0 → v4.0.1
git pull origin main && pip install -e . && openclaw gateway restart

# v3.x → v4.0.0 (schema migration required)
git pull origin main && pip install -e . && python scripts/init_db.py --verbose && openclaw gateway restart
```

---

## 📚 Docs

| Guide | What's in it |
|-------|-------------|
| [INSTALL.md](./INSTALL.md) | Database setup, schema, multi-agent wiring |
| [QUICKSTART.md](./QUICKSTART.md) | Step-by-step first run |
| [docs/AGENT_INTEGRATION.md](./docs/AGENT_INTEGRATION.md) | Compare all agent integrations |
| [docs/CLAUDE_CODE_HOOKS.md](./docs/CLAUDE_CODE_HOOKS.md) | Claude Code CLI automatic hooks |
| [docs/CLAUDE_DESKTOP_MCP.md](./docs/CLAUDE_DESKTOP_MCP.md) | Claude Desktop GUI app MCP setup |
| [docs/OPENCODE_INTEGRATION.md](./docs/OPENCODE_INTEGRATION.md) | OpenCode MCP setup |
| [docs/FEDERATION_RFC.md](./docs/FEDERATION_RFC.md) | Hub/Leaf federation protocol |
| [docs/INDEPENDENT_AND_FEDERATED_MEMORY_MODEL.md](./docs/INDEPENDENT_AND_FEDERATED_MEMORY_MODEL.md) | Memory ownership model |
| [docs/ARCHETYPES_GUIDE.md](./docs/ARCHETYPES_GUIDE.md) | Personality archetypes |
| [docs/AFFECTIVE_DEPLOYMENT_GUIDE.md](./docs/AFFECTIVE_DEPLOYMENT_GUIDE.md) | Affect system deployment |
| [docs/NER_PIPELINE.md](./docs/NER_PIPELINE.md) | Named entity recognition |
| [docs/operations/db-health-runbook.md](./docs/operations/db-health-runbook.md) | DB health and repair |
| [CHANGELOG.md](./CHANGELOG.md) | What's new |

---

## 🤝 Contributing

PRs welcome. Python 3.9+, Node 18+, conventional commits.

```bash
git clone https://github.com/lilubot/nima-core.git
cd nima-core && pip install -e ".[vector]"
python -m pytest tests/
```

---

## Stop Building Bots That Forget

```bash
pip install nima-core && nima-core
```

The first time your bot says *"you mentioned that last week"* — your users will feel it. The first time the hive answers with something no single node knew alone — you'll understand why federation matters.

That's the difference between a tool and something that actually knows you.

MIT License — free for any AI agent, commercial or personal.

---

<p align="center">
  <a href="https://nima-core.ai"><b>🌐 nima-core.ai</b></a> ·
  <a href="https://github.com/lilubot/nima-core">GitHub</a> ·
  <a href="https://clawhub.com/skills/nima-core">ClawHub</a><br/>
  Built by the NIMA Core Team
</p>
