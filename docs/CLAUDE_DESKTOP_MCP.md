# Claude Desktop + NIMA Integration

## Overview

Claude Desktop (the GUI app) supports **MCP (Model Context Protocol)** servers but **not native hooks** like Claude Code CLI.

This setup uses:
- **MCP Server** for tool-based memory operations
- **System Prompt** to instruct Claude to automatically use memory

## Quick Start

### 1. Install MCP Server in Claude Desktop

Edit Claude Desktop's config file:

**macOS:**
```bash
# Create/edit the config
nano ~/Library/Application\ Support/Claude/claude_desktop_config.json
```

**Add this configuration:**
```json
{
  "mcpServers": {
    "nima-memory": {
      "command": "python3",
      "args": [
        "/path/to/nima-core/mcp/claude_desktop_mcp.py"
      ],
      "env": {
        "NIMA_API_URL": "http://127.0.0.1:8766",
        "NIMA_BOT_NAME": "your-bot-name",
        "NIMA_HUMAN_WHO": "your-name",
        "NIMA_AGENT_ID": "claude-desktop"
      }
    }
  }
}
```

The three identity vars do different jobs:
- `NIMA_BOT_NAME` — memory **namespace owner**. Routes Claude Desktop's writes into the same pool as the rest of this operator's bot/agent traffic so retrieval can fuse across CLIs.
- `NIMA_HUMAN_WHO` — canonical **human author** stamped on user-role rows. Must be set separately; the bot's name is never a valid fallback for the human's identity.
- `NIMA_AGENT_ID` — author stamped on assistant-role rows (defaults to `claude-desktop`).

**Windows:**
```json
{
  "mcpServers": {
    "nima-memory": {
      "command": "python",
      "args": [
        "C:\\path\\to\\nima-core\\mcp\\claude_desktop_mcp.py"
      ],
      "env": {
        "NIMA_API_URL": "http://127.0.0.1:8766",
        "NIMA_BOT_NAME": "your-bot-name",
        "NIMA_HUMAN_WHO": "your-name",
        "NIMA_AGENT_ID": "claude-desktop"
      }
    }
  }
}
```

### 2. Restart Claude Desktop

Quit and reopen Claude Desktop for the MCP server to load.

### 3. Add System Prompt

In Claude Desktop, go to Settings → Preferences → System Prompt (or similar depending on version)

**Paste this system prompt:**

```
You have access to a memory system called NIMA (Neural Intelligence Memory Architecture). 

BEFORE responding to the user, you MUST:
1. Call `nima_recall` with a summary of what the user is asking about to retrieve relevant context
2. Use that context to inform your response

AFTER responding, you SHOULD:
1. Call `nima_memorize` to store key insights, decisions, or code from the conversation
2. Include relevant tags like "decision", "code", "bugfix", "architecture", etc.

The memory system helps maintain continuity across conversations. Treat it as essential context, not optional.

To use memory:
- Recall: Call nima_recall with {"query": "what you're looking for"}
- Store: Call nima_memorize with {"text": "key insight to remember", "role": "assistant", "conversationId": "<stable-conversation-id>"}

Pass the same conversationId across the back-and-forth turns of a
single chat so NIMA's boundary-detection buffer flushes coherently.
The 2-hour rolling dedup actually runs on `(namespace, hour-bucket,
text)` — not on conversationId — so restating the same fact within
the same hour will collapse regardless of which conversation it's in.
```

### 4. Verify MCP is Working

Start a new conversation and type:
```
Call nima_status to check if memory is working
```

Claude should respond with something like:
```
NIMA API: ok
Version: 2.0.0
URL: http://127.0.0.1:8766
```

## How It Works

### Unlike Claude Code CLI

| Feature | Claude Code CLI | Claude Desktop |
|---------|-----------------|----------------|
| Hooks | ✅ Native hooks | ❌ Not supported |
| MCP | ✅ Supported | ✅ Supported |
| Automatic | ✅ Fully automatic | ⚠️ Needs system prompt |
| Per-turn | ✅ Yes | ⚠️ Claude decides when |

### Memory Flow

```
User asks question
    ↓
System prompt instructs Claude to recall
    ↓
Claude calls nima_recall tool
    ↓
NIMA returns relevant memories
    ↓
Claude uses context in response
    ↓
Claude calls nima_memorize (if instructed)
    ↓
Memory stored for future sessions
```

## Available Tools

Once MCP is configured, Claude Desktop can call:

### nima_recall
Retrieve relevant memories:
```
Call nima_recall with {"query": "auth system design", "topK": 5}
```

### nima_memorize
Store a memory:
```
Call nima_memorize with {
  "text": "We decided to use JWT with refresh tokens",
  "role": "assistant",
  "memoryType": "decision"
}
```

### nima_status
Check API health:
```
Call nima_status
```

## System Prompt Templates

### Template 1: Developer Focus
```
You are Claude, an AI assistant with persistent memory via NIMA.

CRITICAL INSTRUCTIONS:
1. BEFORE each response, recall relevant context: nima_recall
2. AFTER each response, store key insights: nima_memorize
3. Store: decisions, code patterns, bug fixes, architecture choices
4. Recall: using keywords from the current task

Memory types to use:
- "episodic" for conversation summaries
- "semantic" for facts and concepts  
- "procedural" for how-to steps
- "insight" for discoveries
```

### Template 2: Minimal
```
Use nima_recall before responding and nima_memorize after responding to maintain persistent memory.
```

### Template 3: Research Assistant
```
You are a research assistant with long-term memory.

WORKFLOW:
1. Always start by recalling: nima_recall {"query": "topic keywords"}
2. Reference previous findings in your response
3. Store new findings: nima_memorize {"text": "discovery", "memoryType": "insight"}
4. Link related concepts across sessions
```

## Troubleshooting

### MCP Server Not Loading

1. Check Claude Desktop logs:
   - macOS: `~/Library/Logs/Claude/`
   - Look for MCP-related errors

2. Test the server manually:
   ```bash
   cd /path/to/nima-core
   python3 mcp/claude_desktop_mcp.py
   # Should start without errors
   ```

3. Verify JSON config is valid:
   ```bash
   cat ~/Library/Application\ Support/Claude/claude_desktop_config.json | python3 -m json.tool
   ```

### NIMA API Not Reachable

Ensure NIMA is running:
```bash
curl http://127.0.0.1:8766/health
```

If not running:
```bash
cd ~/nima-core && python3 -m nima_core.api.server
```

### Claude Not Using Tools

1. Make sure system prompt explicitly instructs tool use
2. Start with explicit test: "Call nima_status"
3. Check if MCP tools appear in Claude's tool menu (varies by version)

## Comparison: Desktop vs CLI

| Aspect | Claude Desktop | Claude Code CLI |
|--------|----------------|-----------------|
| **Setup** | MCP config + system prompt | Hooks in settings.json |
| **Automation** | Claude decides when to call | Automatic per-turn |
| **Reliability** | Depends on prompt quality | Guaranteed |
| **Flexibility** | High (Claude chooses) | Fixed behavior |
| **Best for** | GUI users, research | Power users, coding |

## Architecture

```
┌──────────────────┐     ┌─────────────────────┐     ┌─────────────────┐
│  Claude Desktop  │────▶│  MCP Server         │────▶│  NIMA API       │
│  (GUI app)       │     │  (stdio transport)  │     │  (port 8766)    │
│                  │     │                     │     │                 │
│  System Prompt   │     │  • nima_recall      │     │  • memorize     │
│  instructs tool  │     │  • nima_memorize    │     │  • retrieve     │
│  usage           │     │  • nima_status      │     │                 │
└──────────────────┘     └─────────────────────┘     └─────────────────┘
                                                              │
                                                              ▼
                                                      ┌─────────────────┐
                                                      │   graph.sqlite  │
                                                      └─────────────────┘
```

## See Also

- `CLAUDE_CODE_HOOKS.md` - For CLI automatic hooks
- `OPENCODE_INTEGRATION.md` - For OpenCode MCP
- `AGENT_INTEGRATION.md` - Comparison of all approaches
