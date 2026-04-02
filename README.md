<p align="center">
  <img src="assets/banner.png" alt="NIMA Core" width="700" />
</p>

<h1 align="center">NIMA Core</h1>

<p align="center">
  <strong>Noosphere Integrated Memory Architecture</strong><br/>
  Persistent memory, emotional intelligence, and semantic recall for AI agents.
</p>

<p align="center">
  <a href="https://nima-core.ai"><b>🌐 nima-core.ai</b></a> · 
  <a href="https://github.com/lilubot/nima-core">GitHub</a> · 
  <a href="https://clawhub.com/skills/nima-core">ClawHub</a> · 
  <a href="./CHANGELOG.md">Changelog</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-3.2.0-blue" alt="Version" />
  <img src="https://img.shields.io/badge/python-3.8%2B-green" alt="Python" />
  <img src="https://img.shields.io/badge/node-18%2B-green" alt="Node" />
  <img src="https://img.shields.io/badge/license-MIT-brightgreen" alt="License" />
</p>

---

> *Your bot wakes up a stranger every session. NIMA gives it a past.*

Every time an AI agent restarts, it forgets everything. Your name. Your preferences. The context you spent ten messages building. It asks "how can I help you?" like it's never met you before — because it hasn't.

**NIMA Core fixes this.** It gives AI agents persistent memory, emotional awareness, and the ability to *know* the people they talk to. Not just remember facts — *understand* them.

The difference is profound. A bot without NIMA processes you. A bot with NIMA **knows you.**

---

## ⚡ One Command to Remember Everything

```bash
pip install nima-core && nima-core
```

The setup wizard handles everything. Your bot now captures every conversation, indexes it, and recalls the right memories before every response — automatically. No API key needed to start.

```bash
# Or manual install:
git clone https://github.com/lilubot/nima-core.git && cd nima-core
./install.sh && openclaw gateway restart
```

---

## 🆕 What's New in NIMA 3.2.0 (The Unified Era)

NIMA 3.2.0 represents a complete architectural unification. Everything now flows through a single `nima.db` with native extensions, Knowledge Graph extraction, multi-gateway federation, and MCP server support.

### Core Architecture
- **Unified Database** — Single `~/.nima/memory/nima.db` with `sqlite-vec` + GraphQLite + sqlean
- **Knowledge Graph** — Automatic entity/relation extraction from conversations
- **Workspace Awareness** — Every memory knows *where* it happened ("where is it?" solved)

### Scale & Integration
- **Federation Layer** — Query memories across multiple NIMA gateways
- **MCP Server** — External tools (OpenCode, Claude Desktop) access NIMA via Model Context Protocol
- **Hybrid Retrieval** — Vector + FTS5 + Hebbian + Knowledge Graph in one query

### What's Gone
- ❌ Split storage and Ladybug-era dual-backend ops
- ❌ Complex sync jobs between backends
- ❌ Per-tool memory configs (now shared gateway memory)

[Full changelog →](./CHANGELOG.md)

---

## 🧠 What Makes NIMA Different

Three **memory processors** run invisibly on every message:

| Processor | Does |
|-----------|------|
| **Capture** (`nima-memory`) | Records conversation → filters noise → stores semantically |
| **Recall** (`nima-recall-live`) | Searches relevant memories → injects as context before LLM responds |
| **Affect** (`nima-affect`) | Reads emotional tone → updates your bot's real-time affect state |

That third one? **Nobody else does that.**

Under the hood, all processors now write/read from a unified SQLite database (`nima.db`) with `sqlite-vec` and GraphQLite extensions enabled.

---

## 🎭 Emotional Intelligence — The Panksepp 7-Affect System

NIMA tracks your bot's emotional state using the same neurobiological framework that underlies mammalian consciousness: **Panksepp's 7 primary affects**.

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
| 🛡️ **Guardian** | Protective and warm. High CARE and SEEKING. Built to keep people safe. |
| 🧭 **Explorer** | Curious and bold. High SEEKING and PLAY. Loves new territory. |
| 💚 **Empath** | Deeply feeling. High CARE, sensitive to connection and loss. |
| 🔮 **Sage** | Balanced and wise. SEEKING is elevated; nothing dominates. |
| 🃏 **Trickster** | Witty and irreverent. High PLAY. Keeps things interesting. |

```python
from nima_core import DynamicAffectSystem
affect = DynamicAffectSystem(identity_name="my_bot", baseline="guardian")
```

[Full archetypes guide →](./docs/AFFECTIVE_CORE_PROFILES_GUIDE.md)

---

## 🚀 Unified DB Benefits (NIMA 2.0)

- **One file, one truth** — everything lives in `~/.nima/memory/nima.db`
- **Faster operational reliability** — no cross-backend sync jobs or migration drift
- **Native hybrid retrieval** — FTS + vector search (`sqlite-vec`) from the same DB
- **Graph-ready memory** — GraphQLite graph ops available when installed
- **Simpler ops** — fewer moving parts, cleaner backups, easier recovery

---

## 🧹 Memory Pruner — Forgetting as a Feature

Raw transcripts pile up. Old conversations become noise. The Memory Pruner solves this elegantly:

**It distills aging memories into wisdom.**

Every conversation older than N days gets sent through an LLM, compressed into a compact semantic gist, and the raw transcript enters a 30-day suppression limbo. **Restorable if you need it. Gone from active recall if you don't.**

```text
Before: 829 raw conversation turns
After:  5 compact distillations + originals in limbo
```

Your bot's memory gets *smarter* over time — not just larger.

```bash
# Preview what would be pruned
python -m nima_core.memory_pruner --min-age 14

# Run it live
python -m nima_core.memory_pruner --min-age 14 --live

# Restore a suppressed memory
python -m nima_core.memory_pruner --restore 12345
```

Set it and forget it with a nightly cron. Your bot wakes up leaner and sharper every morning.

---

## 🔗 Knowledge Graph — Structured Memory Extraction

NIMA doesn't just store raw text. It extracts **entities** and **relationships** from every conversation:

```python
# From: "David fixed the AtlasDB crash in nima-core"
# Extracts:
#   Entity: David (Person)
#   Entity: AtlasDB (Database)
#   Entity: nima-core (Project)
#   Relation: David → fixed → AtlasDB crash
#   Relation: fix → located_in → nima-core
```

This enables queries like:
- "What projects has David worked on?"
- "Show me all bug fixes in AtlasDB"
- "Where did I fix that crash last week?"

**Tables:** `entities`, `memory_entities`, `knowledge_relations`, `memory_kernels`

---

## 🌐 Federation — Multi-Gateway Memory

Multiple NIMA instances can share memories across a network:

```python
from nima_core.federation import FederationClient

client = FederationClient()

# Query local gateway
local = client.query_local("my project")

# Query all gateways
federated = client.query_federated("David's work")

# Hybrid: local first, widen if needed
hybrid = client.query_hybrid("AtlasDB bug", local_results=3)
```

**Use case:** Parent agent on Nova's gateway queries Lilu's memories when local context is insufficient.

[Gateway registry example →](./config/gateway_registry.example.json)

---

## 🔌 MCP Server — Tool Integration

External tools (OpenCode, Claude Desktop, etc.) access NIMA via **Model Context Protocol**:

```bash
# Start MCP server
python -m nima_core.mcp_server
```

**MCP Resources:**
- `memory://query` — Query memories
- `memory://entity/{name}` — Entity lookup
- `profile://{user_id}` — User profile

**MCP Tools:**
- `query_memories` — Search with natural language
- `store_memory` — Persist conversation
- `get_profile` — Retrieve user profile

**MCP Prompts:**
- `context_injection` — Inject relevant memories into LLM context

[Claude Desktop config](https://modelcontextprotocol.io/quickstart/user):
```json
{
  "mcpServers": {
    "nima-memory": {
      "command": "python",
      "args": ["-m", "nima_core.mcp_server"]
    }
  }
}
```

---

## 🔒 Privacy-First by Design

Everything lives on your machine. There are no NIMA servers. No analytics. No phoning home.

- ✅ All memories stored in `~/.nima/` — your filesystem
- ✅ Local embeddings mode: **zero external network calls**
- ✅ Fine-grained noise filtering (skip heartbeats, skip subagents)
- ❌ No NIMA cloud. It doesn't exist.

---

## 🔧 Configuration

NIMA works out of the box with local embeddings. Upgrade when you're ready:

```bash
# Default (free, offline)
export NIMA_EMBEDDER=local

# Voyage AI (best quality/cost for production)
export NIMA_EMBEDDER=voyage && export VOYAGE_API_KEY=your-voyage-api-key

# OpenAI (if you're already using it)
export NIMA_EMBEDDER=openai && export OPENAI_API_KEY=your-openai-api-key
```

Unified plugin slot config in `openclaw.json` (NIMA 3.2.0+):

```json
{
  "plugins": {
    "slots": {
      "memory": "nima-openclaw-plugin"
    },
    "entries": {
      "nima-openclaw-plugin": {
        "enabled": true,
        "identity_name": "my_bot",
        "baseline": "guardian",
        "affectEnabled": true,
        "retrieveMethod": "hebbian_rrf",
        "maxResults": 7,
        "skipHeartbeats": true,
        "skipSubagents": true
      }
    }
  }
}
```

**Legacy hook format** (pre-3.2.0):
- `nima-memory`, `nima-recall-live`, `nima-affect` — now unified into single slot plugin

---

## 🔄 Upgrading

```bash
# v3.1.x → v3.2.x (unified era - recommended fresh install)
git pull origin main && pip install -e ".[vector]"
./scripts/migrate_to_unified_db.py  # Migrate old databases
openclaw gateway restart

# Pre-3.x → 3.2.x: Major architecture change - see MIGRATION_GUIDE.md
```

[Migration guide →](./MIGRATION_GUIDE.md) | [Federated Model →](./docs/INDEPENDENT_AND_FEDERATED_MEMORY_MODEL.md)

---

## 📚 Documentation

| Guide | What's in it |
|-------|-------------|
| [QUICKSTART.md](./QUICKSTART.md) | Quick start guide |
| [INSTALL.md](./INSTALL.md) | Detailed installation with cron setup |
| [SKILL.md](./SKILL.md) | OpenClaw skill documentation |
| [docs/AFFECTIVE_CORE_PROFILES_GUIDE.md](./docs/AFFECTIVE_CORE_PROFILES_GUIDE.md) | Full personality archetypes guide |
| [docs/INDEPENDENT_AND_FEDERATED_MEMORY_MODEL.md](./docs/INDEPENDENT_AND_FEDERATED_MEMORY_MODEL.md) | Multi-gateway federation architecture |
| [docs/NIMA_2_SPEC.md](./docs/NIMA_2_SPEC.md) | Complete NIMA 2.0 specification |
| [docs/EMBEDDING_STANDARD.md](./docs/EMBEDDING_STANDARD.md) | 768D embedding standard |
| [CHANGELOG.md](./CHANGELOG.md) | What's new |
| [MIGRATION_READINESS.md](./MIGRATION_READINESS.md) | Migration status |

---

## 🤝 Contributing

PRs welcome. Python 3.8+, conventional commits, no walrus operators.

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

Your users will notice. The first time your bot says *"you mentioned that last week"* — they'll feel it. That's the difference between a tool and something that actually knows them.

MIT License — free for any AI agent, commercial or personal.

---

<p align="center">
  <a href="https://nima-core.ai"><b>🌐 nima-core.ai</b></a> ·
  <a href="https://github.com/lilubot/nima-core">GitHub</a> ·
  <a href="https://clawhub.com/skills/nima-core">ClawHub</a><br/>
  Built by the NIMA Core Team
</p>
