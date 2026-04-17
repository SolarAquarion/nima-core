# NIMA Claude Code Integration

## Overview

Native Claude Code hooks for automatic memory persistence. No wrappers needed - just pure hook-based integration.

## Quick Start

### 1. Configure Claude Code Hooks

Add to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/nima-core/scripts/nima_claude_hook.py retrieve"
          }
        ]
      }
    ],
    "AssistantResponse": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/nima-core/scripts/nima_claude_hook.py memorize"
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 /path/to/nima-core/scripts/nima_claude_hook.py memorize"
          }
        ]
      }
    ]
  }
}
```

### 2. Ensure NIMA API is Running

```bash
# Check if running
curl http://localhost:8766/health

# If not, start it
python3 -m nima_core.api.server
```

### 3. Use Claude Code Normally

```bash
claude "Write a hello world function"
```

That's it! Memories are automatically:
- **Retrieved** before each prompt (context injection)
- **Stored** after each assistant response (per-turn)
- **Stored** on exit (backup)

## How It Works

### Hook Events

| Hook | When It Fires | What It Does |
|------|---------------|--------------|
| `UserPromptSubmit` | Before Claude sees your prompt | Retrieves relevant memories, injects as context |
| `AssistantResponse` | After Claude responds | Saves the turn to NIMA |
| `Stop` | When you exit Claude | Saves any unsaved context |

### Memory Flow

```
You type prompt
    ↓
UserPromptSubmit hook → Retrieve memories → Injected into Claude's context
    ↓
Claude sees prompt + memories → Generates response
    ↓
AssistantResponse hook → Saves turn to NIMA
    ↓
You see response
```

### Transcript Format Support

The hook auto-detects and parses:
- **Old format**: `~/.claude/transcripts/*.jsonl`
- **New format**: `~/.claude/projects/<cwd-hash>/<session>.jsonl`

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `NIMA_API_URL` | `http://localhost:8766` | NIMA API endpoint |
| `NIMA_BOT_NAME` | `$USER` | User ID for memories |
| `NIMA_AGENT_ID` | `claude-code` | Agent identifier |
| `NIMA_HOOK_TOP_K` | `5` | Number of memories to retrieve |
| `NIMA_HOOK_DEBUG` | `false` | Enable verbose logging |

## Verification

### Check Memories Are Stored

```bash
sqlite3 ~/.nima/memory/nima.db "SELECT id, who, substr(text,1,50) FROM memory_nodes WHERE who='claude-code' ORDER BY id DESC LIMIT 5;"
```

### Test Retrieve Hook

Start a new Claude session and ask about something you discussed before. You should see `<nima_memory>` blocks in the context.

### Debug Mode

Enable debug logging:

```bash
export NIMA_HOOK_DEBUG=true
claude "test message"
```

## Troubleshooting

### No Memories Stored

1. Check NIMA API is running: `curl http://localhost:8766/health`
2. Check hook script path is correct in `settings.json`
3. Enable debug mode and check stderr output

### Hook Not Firing

1. Ensure `~/.claude/settings.json` is valid JSON
2. Restart Claude Code (hooks loaded at startup)
3. Check Claude version supports hooks (2.0+)

### Retrieve Timeout

The retrieve hook has a 4-second timeout. If NIMA is slow:
- Check Ollama is responding quickly
- Reduce `NIMA_HOOK_TOP_K` to 3
- Ensure NIMA API is on localhost

## Comparison: Hooks vs MCP vs Wrapper

| Approach | Control | Automation | Setup Complexity |
|----------|---------|------------|------------------|
| **Hooks (Recommended)** | Medium | High | Low |
| MCP | High | Manual | Low |
| Wrapper Script | Medium | Medium | Medium |

**Hooks are best** because:
- Zero user friction (works automatically)
- Per-turn persistence (no data loss)
- Context injection (retrieval works)
- No process wrapping needed

## Architecture

```
┌─────────────────┐     ┌─────────────────────┐     ┌─────────────────┐
│   Claude Code   │────▶│  NIMA Hook Script   │────▶│   NIMA API      │
│   (with hooks)  │     │  (retrieve/memorize)│     │   (port 8766)   │
└─────────────────┘     └─────────────────────┘     └─────────────────┘
                                                              │
                                    ┌─────────────────────────┘
                                    ▼
                              ┌─────────────────┐
                              │   graph.sqlite  │
                              └─────────────────┘
```

## See Also

- `nima_claude_hook.py` - The hook script
- `../mcp/nima_server.py` - Alternative MCP server approach
- `FEDERATION_LEAF_SETUP.md` - For multi-node memory sync
