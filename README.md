<p align="center">
  <img src="assets/banner.png" alt="NIMA Core" width="700" />
</p>

<h1 align="center">NIMA Core</h1>

<p align="center">
  <strong>Neural Integrated Memory Architecture</strong><br/>
  Persistent memory, emotional intelligence, and semantic recall for AI agents.
</p>

<p align="center">
  <a href="https://nima-core.ai"><b>🌐 nima-core.ai</b></a> · 
  <a href="https://github.com/lilubot/nima-core">GitHub</a> · 
  <a href="https://clawhub.com/skills/nima-core">ClawHub</a> · 
  <a href="./CHANGELOG.md">Changelog</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-4.0.0-blue" alt="Version" />
  <img src="https://img.shields.io/badge/python-3.9%2B-green" alt="Python" />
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

## 🆕 What's New in v4.0.0

- **SOMNI-NIMA** — Dream consolidation with Hebbian learning, vector-space clustering, and synthetic memory generation
- **Unified SQLite Backend** — Single database with sqlean + sqlite_vec extensions; LadybugDB removed
- **NER Enrichment** — Named entity recognition pipeline with audit gates for memory annotation
- **Dream Vectors** — Embedding-based dream clustering for cross-memory pattern discovery
- **Schema v4 Migration** — New tables: `dream_vectors`, `somni_consolidation_runs`, `dream_memories`, `hebbian_edges`, `ner_annotations`

[Full changelog →](./CHANGELOG.md)

---

## 🧠 What Makes NIMA Different

The unified plugin runs three memory systems invisibly on every message:

| System | Does |
|--------|------|
| **Memory Capture** | Captures conversation → filters noise → stores semantically |
| **Live Recall** | Searches relevant memories → injects as context before LLM responds |
| **Affect Tracking** | Reads emotional tone → updates your bot's real-time affect state |

That third one? **Nobody else does that.**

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

[Full archetypes guide →](./docs/ARCHETYPES_GUIDE.md)

---

## 🚀 Performance That Doesn't Slow You Down

Unified SQLite backend with optional extensions for production workloads:

| Metric | SQLite (base) | SQLite + sqlite_vec |
|--------|--------------|---------------------|
| Text search (FTS5) | **9ms** | **9ms** |
| Vector search | brute-force ~50ms | **native HNSW ~18ms** |
| Full recall cycle | ~50ms | **~25ms** |
| Recall context overhead | ~30 tokens | ~30 tokens |
| Memory footprint (10K) | ~60 MB | ~65 MB |

Single file. Zero config. WAL mode for concurrent access.

### Retrieval wiring, as it exists today

NIMA's current fast path is:

```text
query
  → embed(query)
  → memories_vec (sqlite-vec HNSW index)
  → seed memory IDs
  → keyword recall (FTS5) + response-pattern recall
  → graph expansion (hebbian_edges via GraphRetriever)
  → Hebbian expansion
  → RRF fuse
```

Important details:
- The vector index table is named **`memories_vec`**.
- `memory_nodes.embedding` stores the canonical float32 embedding blob.
- `memories_vec` is the **accelerator index**, keyed by `memory_id` back to `memory_nodes(id)`.
- Graph recall is **wired** through `GraphRetriever`, which expands the vector seeds over `hebbian_edges`.
- If `sqlite-vec` is unavailable, `RRFRetriever` falls back to a numpy cosine scan over `memory_nodes.embedding`.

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

# Unified LLM config (used by llm_client + cognition/NER/pruner/spatial paths)
export NIMA_LLM_PROVIDER=openai
export NIMA_LLM_API_KEY=your-llm-api-key
export NIMA_LLM_MODEL=gpt-4o-mini
export NIMA_LLM_BASE_URL=https://api.openai.com/v1
```

Full hook config in `openclaw.json`:

```json
{
  "plugins": {
    "allow": ["nima-openclaw-plugin"],
    "slots": {
      "memory": "nima-openclaw-plugin"
    },
    "entries": {
      "nima-openclaw-plugin": {
        "enabled": true,
        "config": {
          "identityName": "my_bot",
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

If you still have old `nima-memory` / `nima-recall-live` hook-era config, the v4 path is the **memory slot** above, backed by the NIMA API server.

---

## 🔄 Upgrading

```bash
# v3.x → v4.0.0 (runs schema migration automatically)
git pull origin main && pip install -e . && python scripts/init_db.py --verbose && openclaw gateway restart
```

See [CHANGELOG.md](./CHANGELOG.md) for migration details.

---

## 📚 Docs

| Guide | What's in it |
|-------|-------------|
| [SETUP_GUIDE.md](./SETUP_GUIDE.md) | Step-by-step installation |
| [QUICK_REFERENCE.md](./QUICK_REFERENCE.md) | Command cheat sheet |
| [docs/ARCHETYPES_GUIDE.md](./docs/ARCHETYPES_GUIDE.md) | Full personality archetypes guide |
| [INSTALL.md](./INSTALL.md) | Database setup and schema reference |
| [docs/EMBEDDING_PROVIDERS.md](./docs/EMBEDDING_PROVIDERS.md) | All embedding options |
| [CHANGELOG.md](./CHANGELOG.md) | What's new |

---

## 🤝 Contributing

PRs welcome. Python 3.9+, conventional commits.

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
