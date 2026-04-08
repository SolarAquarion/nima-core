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
# Check database is live
sqlite3 ~/.nima/memory/nima.db "SELECT COUNT(*) FROM memory_nodes;"

# Run full diagnostic
./scripts/doctor.sh

# Test memory capture
curl -X POST http://localhost:8766/memorize \
  -H "Content-Type: application/json" \
  -d '{"text": "Test memory", "userId": "test"}'
```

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

See [README.md](./README.md) for full configuration options.
