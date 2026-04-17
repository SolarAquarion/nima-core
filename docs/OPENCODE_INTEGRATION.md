# OpenCode + NIMA Integration

## Overview

OpenCode supports memory integration via **MCP (Model Context Protocol)**. Unlike Claude Code's native hooks, OpenCode requires explicit tool calls for memory operations.

## Quick Start

### 1. Install MCP Server

Already configured in `~/.config/opencode/opencode.json`:

```json
{
  "mcp": {
    "nima-memory": {
      "type": "local",
      "command": [
        "python3",
        "/path/to/nima-core/lilu_core/mcp_servers/nima_server.py"
      ],
      "environment": {
        "PYTHONPATH": "/path/to/nima-core"
      }
    }
  }
}
```

### 2. Ensure NIMA API is Running

```bash
curl http://localhost:8766/health
```

### 3. Use Memory Tools in OpenCode

While chatting with OpenCode, explicitly call:

```
@nima-memory nima_recall "auth system design"
@nima-memory nima_memorize "Just implemented JWT refresh tokens"
@nima-memory nima_status
```

## MCP Tools Available

| Tool | Purpose | Usage |
|------|---------|-------|
| `nima_memorize` | Store text/memory | `@nima-memory nima_memorize "content here"` |
| `nima_recall` | Query memories | `@nima-memory nima_recall "query"` |
| `nima_status` | Check API health | `@nima-memory nima_status` |

## Comparison: OpenCode vs Claude Code

| Feature | OpenCode (MCP) | Claude Code (Hooks) |
|---------|----------------|---------------------|
| **Automatic persistence** | ❌ Manual tool calls | ✅ Automatic per-turn |
| **Context injection** | ❌ Manual recall | ✅ Automatic retrieve |
| **Setup complexity** | Low (MCP config) | Low (hooks config) |
| **User control** | High (explicit) | Medium (implicit) |
| **Works offline** | ✅ Yes | ✅ Yes |

## Why OpenCode Needs Manual Calls

OpenCode doesn't support native hooks like Claude Code. The only integration point is MCP, which requires:
1. User explicitly asking the agent to use the tool
2. Or the agent deciding on its own to call the tool

**Neither is automatic** - you must intentionally use `@nima-memory` commands.

## Workaround: Wrapper Script

For automatic capture, wrap OpenCode:

```bash
#!/bin/bash
# opencode-nima-wrapper.sh

SESSION_ID="opencode-$(date +%s)"
LOG_FILE="/tmp/opencode-${SESSION_ID}.log"

# Run opencode, capture all output
opencode "$@" 2>&1 | tee "${LOG_FILE}"

# After exit, parse and save to NIMA
python3 << 'EOF'
import sys
# Update path to your nima-core installation
sys.path.insert(0, '/path/to/nima-core')
from lilu_core.mcp_servers.nima_server import create_nima_api

# Parse log and send to NIMA
# (Implementation depends on log format)
EOF

rm -f "${LOG_FILE}"
```

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `NIMA_API_URL` | `http://127.0.0.1:8766` | NIMA API endpoint |
| `NIMA_BOT_NAME` | `opencode` | User ID for memories |
| `NIMA_HOOK_TOP_K` | `7` | Default retrieve count |

## Architecture

```
┌─────────────────┐     ┌──────────────────┐     ┌─────────────────┐
│   OpenCode      │────▶│  MCP Server      │────▶│   NIMA API      │
│   (user asks    │     │  (stdio transport)│     │   (port 8766)   │
│   for @nima)    │     │                  │     └─────────────────┘
└─────────────────┘     └──────────────────┘              │
                                    │                      │
                                    └──────────────────────┘
                                                           ▼
                                                   ┌─────────────────┐
                                                   │   graph.sqlite  │
                                                   └─────────────────┘
```

## Best Practices

1. **Start sessions with recall**: `@nima-memory nima_recall "current task"`
2. **Save key insights**: `@nima-memory nima_memorize "Important decision: ..."`
3. **End with summary**: `@nima-memory nima_memorize "Session summary: ..."`

## Troubleshooting

### MCP Server Not Found

```bash
# Check if server file exists
ls -la /path/to/nima-core/lilu_core/mcp_servers/nima_server.py

# If missing, recreate it from the template
```

### Tool Calls Fail

1. Check NIMA API: `curl http://localhost:8766/health`
2. Restart OpenCode to reload MCP
3. Check OpenCode logs for MCP errors

### No Memories Retrieved

- Ensure `nima_recall` is being called with a relevant query
- Check memories exist: `sqlite3 ~/.nima/memory/nima.db "SELECT count(*) FROM memory_nodes;"`

## See Also

- `CLAUDE_CODE_HOOKS.md` - For automatic (hook-based) integration
- `nima_server.py` - The MCP server implementation
- `FEDERATION_LEAF_SETUP.md` - For multi-node memory sync

## Future: Native Hooks

If OpenCode adds native hook support (like Claude Code's `hooks` config), we can implement automatic persistence. Until then, MCP with explicit tool calls is the only option.
