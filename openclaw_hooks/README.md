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

## Configuration

The hooks look for memory scripts in these locations (in order):

**nima-capture:**
1. `{workspace}/lilu_core/cli/capture.py`
2. `{workspace}/nima-core/cli/capture.py`

**nima-recall:**
1. `{workspace}/lilu_core/cli/quick_recall.py`
2. `{workspace}/lilu_core/cli/recall.py`

To use with your own memory system, either:
1. Place your scripts at the paths above, OR
2. Modify the `findCaptureScript()` / `findRecallScript()` functions in the handlers

### Custom Memory Backend

If you have a different memory system, create scripts with this interface:

**capture.py:**
```bash
python3 capture.py <who> <what> --importance <0-1> --type <type>
```

**recall.py:**
```bash
python3 recall.py <query> --top <n> --compact
```

## Requirements

- Python 3 with memory system CLI (lilu_core or custom)
- OpenClaw with internal hooks support

## License

MIT