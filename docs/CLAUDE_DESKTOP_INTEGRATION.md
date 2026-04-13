# Connecting NIMA to Claude Desktop via MCP

NIMA ships an MCP (Model Context Protocol) server that exposes 4 tools to
Claude Desktop (and any other MCP client). The server is a thin wrapper
around the NIMA HTTP API at `http://localhost:8766` — it routes every
call through the normal API, so retrieval, capture, and namespace
isolation all run through the same production code path.

## Prerequisites

- NIMA is installed and the API server is running on port 8766.
  Verify with: `curl -sf http://localhost:8766/health`
- Python 3.11+ with the `mcp` package importable in the same environment
  that NIMA runs from. Verify with: `python3 -c "import mcp; print(mcp.__file__)"`
- Claude Desktop installed.

## Claude Desktop configuration

Add the following block to your `claude_desktop_config.json`. On macOS
the file lives at `~/Library/Application Support/Claude/claude_desktop_config.json`.

```json
{
  "mcpServers": {
    "nima-memory": {
      "command": "python3",
      "args": ["-m", "nima_core.mcp_server.server"],
      "env": {
        "PYTHONPATH": "/absolute/path/to/nima-core"
      }
    }
  }
}
```

Replace `/absolute/path/to/nima-core` with the repo root. If you
installed NIMA as an editable package (`pip install -e .`) you can omit
`PYTHONPATH`, but the explicit path is safer for Claude Desktop which
may not inherit your shell's Python environment.

Restart Claude Desktop after saving the config.

## Tools exposed

| Tool            | Purpose                                       | Required args                 |
|-----------------|-----------------------------------------------|-------------------------------|
| `nima_memorize` | Persist a memory to NIMA                      | `text`, `user_id`             |
| `nima_recall`   | Query memories via hybrid RRF retrieval       | `query`, `user_id`            |
| `nima_health`   | Liveness check for the NIMA backend           | (none)                        |
| `nima_forget`   | Delete a memory by id (namespace-enforced)    | `memory_id`, `user_id`        |

All tools **require** a `user_id` (except `nima_health`) which maps to
the `memory_nodes.namespace` column. Memories are isolated per
namespace — you can only recall or delete memories you stored under
your own `user_id`. Calling `nima_memorize`, `nima_recall`, or
`nima_forget` without `user_id` returns an error.

Note: `lilu` is the canonical/default namespace at the DB schema
level (it is the value of `memory_nodes.namespace DEFAULT` and the
target of the PR1 backfill), but MCP tool calls should always pass
an explicit `user_id` rather than relying on that default.

## Recommended usage pattern (read this before you start)

MCP tools are **agent-initiated**: Claude Desktop only calls
`nima_memorize` / `nima_recall` when the model decides to. This is
fundamentally different from NIMA's OpenClaw plugin path, where hooks
fire on every turn and capture/recall happen automatically. If you plug
in the MCP server and start chatting, the model will almost always
forget to use it.

The highest reliability-per-effort pattern inside Claude Desktop today
is **trigger-word conventions backed by aggressive project
instructions**.

### Step 1 — Create a NIMA project

In Claude Desktop, create a new project named "NIMA" (or anything you
like). Paste the following into the project's system instructions:

```text
You have access to NIMA, a persistent memory store, via 4 MCP tools:
nima_memorize, nima_recall, nima_health, nima_forget. My user_id is "lilu".

## Recall triggers (call nima_recall first, always, before answering)
- Any question containing: "what did I", "did I ever", "remind me",
  "what do you know about", "last time", "previously", "before"
- Any question about a person, project, tool, or decision by name
- Any "how did we" / "why did we" question
- The first message of any new conversation (recall the topic)

## Memorize triggers (call nima_memorize after the turn)
- User says "remember:" or "note:" or "save:" — memorize everything that
  follows the colon, verbatim
- User states a decision, preference, or fact about themselves, a
  project, or a tool ("I prefer X over Y", "we decided to", "the API
  lives at")
- User solves a problem or makes a discovery worth keeping

When calling nima_memorize, use user_id="lilu" and put the full context
of the fact in the `text` argument — future-you needs to understand it
without the surrounding chat context.

Never ask permission before calling these tools. Just do it.
```

Replace `lilu` with your own `user_id` if you've changed the default.

### Step 2 — Use trigger words

Day-to-day, you only need two habits:

- **To save:** prefix with `remember:` — e.g. "remember: the nima API
  port is 8766, not 8767 — I got this wrong three times today."
- **To recall:** ask as a question — "what did I decide about auth?",
  "remind me why we picked sqlite-vec over faiss", etc. The
  instructions above tell Claude to call `nima_recall` first.

The `remember:` prefix is the single most reliable save mechanism. It's
unambiguous enough that the model obeys it reliably.

### Step 3 (optional) — Keyboard shortcuts

On macOS: **System Settings → Keyboard → Text Replacements**. Add:

| Replace | With                          |
|---------|-------------------------------|
| `;r`    | `remember:` (with trailing space) |
| `;q`    | `recall:` (with trailing space)   |

Now saving is two keystrokes. On Windows/Linux, AutoHotkey and espanso
offer the same thing.

### What you still lose vs the OpenClaw hook path

Even with perfect trigger hygiene, two things are strictly worse than
hooks:

- **Ambient turn-by-turn recall.** A chat about React won't
  auto-surface memories about a related auth decision unless you ask.
  You're trading passive injection for active triggers.
- **Capture of conversations you didn't tag.** If you never say
  "remember:" and Claude doesn't spot a decision/preference pattern,
  the turn isn't saved. Hooks capture everything by default.

If ambient behavior matters more than effortless setup, the real
answer isn't a better MCP prompt — it's an API proxy that wraps
Anthropic's API, injects `nima_recall` into every request, and fires
`nima_memorize` on every response. That's out of scope for this PR but
worth considering if trigger words prove insufficient in practice.

## Manual verification

Once Claude Desktop is connected, try the following in a chat:

1. **Store:** "Remember that I'm using `nima_memorize` to test the
   integration — user_id lilu."
2. **Recall:** "What was I just testing with `nima_memorize`? Use
   `nima_recall` with user_id lilu."
3. **Health:** "Run `nima_health`."
4. **Forget:** If Recall returned a memory id, "Call `nima_forget` on
   memory id <N> with user_id lilu."

A successful pass shows all four tool calls returning without error,
with Recall surfacing the exact memory you stored in step 1.

## Troubleshooting

- **"error: HTTP 404: memory not found in namespace"** — the
  `memory_id` you passed to `nima_forget` either doesn't exist or
  belongs to a different `user_id`. This is intentional: the server
  returns 404 (not 403) to avoid leaking row existence across
  namespaces.
- **"error: HTTP 500"** on recall — check the NIMA API logs
  (`~/.nima/memory/logs/` or wherever your `NIMA_LOG_LEVEL` writes).
  Most commonly means the API process was restarted and hasn't
  finished loading the vec0 index yet.
- **Claude Desktop can't find the server** — confirm `python3 -m
  nima_core.mcp_server.server` runs standalone from your shell with
  the same `PYTHONPATH`. The MCP stdio transport exits on import
  errors; running it directly surfaces the traceback.
- **Tools don't appear in Claude Desktop** — after editing
  `claude_desktop_config.json` you must fully quit and reopen Claude
  Desktop (not just close the window).

## Architecture

```text
Claude Desktop
     │ MCP stdio
     ▼
nima_core/mcp_server/server.py  (4 tools, stateless)
     │ HTTP
     ▼
nima_core/api/server.py  (NIMA FastAPI, port 8766)
     │
     ▼
~/.nima/memory/nima.db  (SQLite: memory_nodes + memory_fts + memories_vec)
```

The MCP server deliberately holds no state and makes no direct database
calls. This keeps namespace enforcement, dedup logic, brain-spatial
classification, entity extraction, and the RRF retrieval stack in
exactly one place: the HTTP API. The MCP server exists only to adapt
Claude Desktop's tool-calling interface to that API.

## What's not in PR1

Namespace enforcement in the retrieval layer, dedup-hash guards on
write, confidence bucketing, and the 50×50 100% recall test harness
are scoped to PR2 (recall hardening). See
`.omc/plans/ralplan-nima-mcp-consolidation.md` for details.
