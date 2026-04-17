# NIMA Multi-Agent Integration Summary

## Supported Agents

| Agent | Integration Type | Automation Level | Documentation |
|-------|------------------|------------------|---------------|
| **Claude Code** | Native Hooks | Automatic | [`CLAUDE_CODE_HOOKS.md`](CLAUDE_CODE_HOOKS.md) |
| **OpenCode** | MCP (Manual) | Manual | [`OPENCODE_INTEGRATION.md`](OPENCODE_INTEGRATION.md) |
| **OpenClaw** | Plugin | Automatic | Built-in |

## Quick Reference

### Claude Code (Recommended)

```json
// ~/.claude/settings.json
{
  "hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "python3 /path/to/nima-core/scripts/nima_claude_hook.py retrieve"}]}],
    "AssistantResponse": [{"hooks": [{"type": "command", "command": "python3 /path/to/nima-core/scripts/nima_claude_hook.py memorize"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "python3 /path/to/nima-core/scripts/nima_claude_hook.py memorize"}]}]
  }
}
```

**Result**: Fully automatic per-turn persistence + context injection

### OpenCode

```json
// ~/.config/opencode/opencode.json
{
  "mcp": {
    "nima-memory": {
      "type": "local",
      "command": ["python3", "/path/to/nima_server.py"]
    }
  }
}
```

**Usage**: Explicit tool calls
```
@nima-memory nima_recall "context query"
@nima-memory nima_memorize "important insight"
```

### OpenClaw

Built-in via `nima-openclaw-plugin`:
- Automatic on every message
- Configurable via `~/.openclaw/config.json`

## Common Configuration

All integrations use the same NIMA API:

```bash
# Ensure NIMA is running
curl http://localhost:8766/health

# Environment variables (optional)
export NIMA_API_URL="http://localhost:8766"
export NIMA_BOT_NAME="your-name"
```

## Memory Flow

```
┌──────────────┐    ┌─────────────┐    ┌─────────────┐
│  Claude Code │───▶│  NIMA Hook  │───▶│  NIMA API   │
│  (automatic) │    │  (retrieve/ │    │  (persist/  │
│              │    │   memorize) │    │   recall)   │
└──────────────┘    └─────────────┘    └──────┬──────┘
                                              │
┌──────────────┐    ┌─────────────┐          │
│   OpenCode   │───▶│  MCP Tool   │──────────┘
│   (manual)   │    │  (@nima-)   │
└──────────────┘    └─────────────┘

                         │
                         ▼
                   ┌─────────────┐
                   │ graph.sqlite│
                   │ ( memories) │
                   └─────────────┘
```

## See Also

- `CLAUDE_CODE_HOOKS.md` - Full Claude Code setup guide
- `OPENCODE_INTEGRATION.md` - OpenCode MCP setup
- `FEDERATION_LEAF_SETUP.md` - Multi-node sync
