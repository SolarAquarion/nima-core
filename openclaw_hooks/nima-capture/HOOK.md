# NIMA Capture Hook

Automatically captures conversations into NIMA memory on every incoming message.

## What it does

- Listens to `message_received` events from any channel (Telegram, Discord, etc.)
- Extracts sender info and message content
- Calculates importance score based on keywords and patterns
- Stores in NIMA episodic memory for later recall

## Installation

Add to your `openclaw.json`:

```json
{
  "hooks": {
    "internal": {
      "enabled": true,
      "entries": {
        "nima-capture": {
          "enabled": true
        }
      }
    }
  }
}
```

Place the hook in:
- `~/.openclaw/hooks/nima-capture/` (for this bot)
- Or in your skill: `skills/nima-core/hooks/nima-capture/`

## Configuration

```json
{
  "hooks": {
    "internal": {
      "entries": {
        "nima-capture": {
          "enabled": true,
          "min_length": 10,
          "importance_base": 0.3,
          "importance_boost_keywords": ["important", "remember", "don't forget"],
          "skip_patterns": ["HEARTBEAT", "System:"],
          "capture_assistant": false,
          "max_content_length": 500
        }
      }
    }
  }
}
```

| Option | Default | Description |
|--------|---------|-------------|
| `enabled` | `true` | Enable/disable the hook |
| `min_length` | `10` | Skip messages shorter than this |
| `importance_base` | `0.3` | Base importance score |
| `importance_boost_keywords` | [...] | Keywords that boost importance |
| `skip_patterns` | [...] | Patterns to skip (system messages, etc.) |
| `capture_assistant` | `false` | Also capture assistant responses |
| `max_content_length` | `500` | Truncate long messages |

## Events Handled

- `message_received` - Captures incoming messages

## How it works

1. Message arrives via any channel (Telegram, Discord, etc.)
2. Hook extracts `who` (sender) and `what` (content)
3. Calculates importance score based on:
   - Keywords ("important", "remember", etc.)
   - Questions (?)
   - Emotional indicators (!, emojis)
   - Message length
4. Calls `nima.capture(who, what, importance)`
5. Memory is stored and available for recall

## Dependencies

- `nima-core` package must be installed
- Python 3 with `nima_core.NimaCore` available

## Example Output

```text
[nima-capture] ✓ David: "Remember to check the config tomorrow" (importance=0.45)
[nima-capture] ✓ David: "Build the capture hook now" (importance=0.40)
```

## Integration with NIMA Recall

This hook works together with `nima-recall`:
- **nima-capture**: Writes memories on each message
- **nima-recall**: Reads relevant memories at session start

Together they provide full conversational memory persistence.