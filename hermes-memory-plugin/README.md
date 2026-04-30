# NIMA Memory Provider for Hermes Agent

Thin HTTP bridge that wires Hermes' `MemoryProvider` lifecycle into the NIMA v4.0 memory system.

## What It Does

| Hermes Hook | NIMA Action |
|-------------|-------------|
| `prefetch(query)` | `POST /retrieve` — hybrid RRF (vector + FTS5 + Hebbian + graph + **affect resonance**) |
| `sync_turn(user, asst)` | `POST /memorize` — persist turn with boundary detection |
| `on_session_end(messages)` | `POST /memorize` with `sessionEnded=true` — force boundary flush |
| `on_memory_write(action, target, content)` | `POST /memorize` — mirror built-in MEMORY.md writes |
| `on_delegation(task, result)` | `POST /memorize` — store subagent observations |
| Tools: `nima_recall`, `nima_memorize`, `nima_profile`, **`nima_affect`** | Direct API calls for explicit control |

## Architecture

All intelligence lives inside NIMA:
- **Retrieval**: RRF fusion, spatial filtering, affect-guided boost
- **Storage**: dedup, brain-spatial classification, entity extraction, NER
- **Affective core**: Panksepp 7-affect tagging happens automatically on every memorize
- **Boundary detection**: Phase-8 topic buffers crystallize at natural conversation boundaries
- **Federation**: NIMA's sync_daemon pushes pending rows to the hub and pulls new memories back — the plugin doesn't need to know about it

## Installation

### 1. Ensure NIMA API is running

```bash
cd ~/.openclaw/workspace/nima-core
python -m nima_core.api.server
# or however you start it (port 8766 by default)
```

### 2. Symlink or copy the plugin into Hermes

```bash
# Create user plugins dir if missing
mkdir -p ~/.hermes/plugins

# Symlink (recommended — picks up git pulls automatically)
ln -s ~/.openclaw/workspace/nima-core/hermes-memory-plugin ~/.hermes/plugins/nima

# Or copy if you prefer a snapshot
cp -r ~/.openclaw/workspace/nima-core/hermes-memory-plugin ~/.hermes/plugins/nima
```

### 3. Activate in Hermes config

Edit `~/.hermes/config.yaml`:

```yaml
memory:
  provider: nima
```

### 4. (Optional) Environment variables

Add to `~/.hermes/.env` or your shell profile:

```bash
# NIMA API endpoint (default: http://localhost:8766)
export NIMA_API_URL=http://localhost:8766

# Memory namespace — this is your user_id in NIMA. Drives the
# `userId` field on /memorize and /retrieve so Hermes' writes
# land in the same pool as the rest of this operator's traffic.
export NIMA_BOT_NAME=pinky

# Canonical human-author identity stamped on user-role rows'
# `who` column. Set this separately from NIMA_BOT_NAME — the
# bot's name is never a valid fallback for the human's `who`,
# and stamping the human's prompts with the bot's identity
# breaks retrieval-by-author. Defaults to "human" when unset.
export NIMA_HUMAN_WHO=david

# Agent attribution stamped on assistant turns
export NIMA_AGENT_ID=hermes@pinky

# Recall depth (default: 7)
export NIMA_HOOK_TOP_K=7

# Memory type filter (default: episodic,semantic,profile,case,skill)
export NIMA_MEMORY_TYPES=episodic,semantic,profile,case,skill

# Enable Phase-8 boundary buffering (default: true)
export NIMA_BOUNDARY_DETECTION=true

# Affect resonance weight for retrieval boost (default: 0.3)
export NIMA_AFFECT_WEIGHT=0.3
```

Restart Hermes after changing config.

## Affect-Guided Retrieval

Every `prefetch()` and `nima_recall` call now **infers a Panksepp 7-affect vector** from the user's message and passes it to NIMA's `/retrieve` endpoint. This boosts emotionally resonant memories — when you're worried about health, health-related memories rank higher.

The inference is **fully local** (no API calls). It uses keyword heuristics mapped to:
- **SEEKING** — curiosity, exploration
- **RAGE** — anger, frustration
- **FEAR** — anxiety, worry
- **LUST** — desire, passion
- **CARE** — nurturing, love
- **PANIC** — distress, grief
- **PLAY** — joy, humor

The model can also call **`nima_affect()`** to inspect the current emotional state of the conversation.

## CLI

A standalone CLI is included for quick memory operations outside of Hermes:

```bash
# Install symlink (done once)
sudo ln -s ~/.openclaw/workspace/nima-core/hermes-memory-plugin/nima_cli.py /usr/local/bin/nima

nima status                    # API health + memory overview
nima recall "Melissa health"   # Query memories
nima memorize "Important fact" # Manually store
nima profile                   # Show user profile
nima affect "I am worried"     # Analyze emotional tone
nima test                      # Full connectivity test
```

The CLI reads `~/.nima/.env` for `NIMA_API_PORT` (default 8766),
`NIMA_BOT_NAME` (namespace owner), and `NIMA_HUMAN_WHO` (canonical
human author stamped on `nima memorize` writes — defaults to
`"human"` when unset). `NIMA_BOT_NAME` is never a valid fallback
for `NIMA_HUMAN_WHO`; set it separately if you care about
retrieval-by-author.

## Tools

When active, the model can call:

- **`nima_recall(query, top_k?)`** — Explicit memory search with affect resonance. Use when automatic prefetch didn't surface what you need.
- **`nima_memorize(text)`** — Persist an explicit fact/insight.
- **`nima_profile()`** — Fetch structured user profile.
- **`nima_affect()`** — Show current Panksepp 7-affect state and history.

## Updating

Because the plugin is symlinked into `~/.hermes/plugins/nima`, any `git pull` in the `nima-core` repo automatically updates it. No manual copy step needed.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| "NIMA API not reachable" | Ensure NIMA server is running on port 8766 |
| No memories injected | Check `NIMA_BOT_NAME` matches your NIMA namespace |
| Empty recall | Verify Ollama is running with `nomic-embed-text` pulled |
| Federation not syncing | Check `NIMA_FEDERATION_HUB_URL` and leaf JWT in `~/.nima/federation/` |

## License

MIT — same as nima-core.
