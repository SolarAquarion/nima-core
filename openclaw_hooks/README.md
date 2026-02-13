# OpenClaw Hooks for NIMA Core

These hooks provide memory and affect integration for OpenClaw-based agents.

## Installation

Copy the desired hook folders to your OpenClaw hooks directory:

```bash
# Install all hooks
cp -r openclaw_hooks/* ~/.openclaw/hooks/

# Or install individually
cp -r openclaw_hooks/nima-capture ~/.openclaw/hooks/
cp -r openclaw_hooks/nima-recall ~/.openclaw/hooks/
cp -r openclaw_hooks/nima-bootstrap ~/.openclaw/hooks/
```

Then enable in your `openclaw.json`:

```json
{
  "hooks": {
    "internal": {
      "enabled": true,
      "entries": {
        "nima-capture": { "enabled": true },
        "nima-recall": { "enabled": true },
        "nima-bootstrap": { "enabled": true }
      }
    }
  }
}
```

## Hooks

### nima-capture

Captures incoming messages to NIMA memory.

- Listens to `message_received` events
- Extracts sender and content
- Calculates importance score
- Stores in memory for later recall

### nima-recall

Recalls relevant memories at session start.

- Queries NIMA memory based on conversation context
- Injects relevant memories into agent context
- Lightweight, no model loading

### nima-bootstrap

Shows NIMA memory status at session start.

- Displays memory count
- Shows V2 cognitive stack status
- Provides quick reference for memory commands

## Requirements

- Python 3 with `nima_core` package or `lilu_core` memory system
- OpenClaw with internal hooks support

## License

MIT