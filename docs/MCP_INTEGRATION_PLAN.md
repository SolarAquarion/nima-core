# NIMA MCP Integration + 100% Recall Architecture Plan

**Date:** 2026-04-12
**Status:** HISTORICAL — superseded by consensus plan and user docs
**Author:** Lilu

> **This document is frozen.** It was the original brainstorm that drove the
> MCP work. It was superseded before any of the recall-hardening steps
> shipped, because the initial implementation (`mcp/server.py`) duplicated
> the existing API-routed MCP server and its retrieval path was broken
> (vec0 query referenced columns that don't exist, silently fell back to
> LIKE).
>
> **Read these instead:**
> - `.omc/specs/deep-dive-nima-mcp-integration-100-recall.md` — trace-backed
>   spec showing the dead semantic path and why the original plan was
>   shipping false recall guarantees.
> - `.omc/plans/ralplan-nima-mcp-consolidation.md` — consensus-approved
>   implementation plan (PR1 consolidation + PR2 recall hardening).
> - `docs/CLAUDE_DESKTOP_INTEGRATION.md` — user-facing setup guide for the
>   shipped MCP server.

---

## Problem Statement

NIMA today runs as a background API server for Lilu. Memories are captured silently, recalled via semantic search. This architecture has a fundamental limitation: **recall is probabilistic, not guaranteed**.

Goals:
1. Enable Claude Desktop (and any MCP client) to store and recall NIMA memories
2. Achieve 100% recall — every stored memory is findable, every query returns the right memory
3. Build a production-ready MCP server that is reliable, confirmable, and isolated

---

## Section 1: Why Current Recall Is Not 100%

### The Semantic Search Problem

NIMA's current recall uses approximate nearest-neighbor (ANN) search via vec0:
- Query text → embedded → top-K nearest memory vectors
- The embedding model maps meaning to coordinates in high-dimensional space
- ANN finds neighbors within a radius — not the single correct answer

**Failure modes:**

| Failure | What happens |
|---------|--------------|
| Query embedding drift | "auth migration" → vector points away from "JWT security" memory |
| Common word dominance | "what did I do today" → "today" pulls focus from the actual topic |
| Threshold sensitivity | The top-K cutoff might exclude the right memory |
| Time-decay distortion | Old memories with similar text but different meaning survive |

### Symbolic Search Gap

NIMA has metadata columns (lobe, region, cortex, tags) but they're used as post-filters, not primary search paths. Retrieval relies on embeddings alone.

---

## Section 2: The Hybrid Architecture

### Core Principle

Hybrid search = **semantic** + **symbolic** run simultaneously, results intersected.

```text
Query: "who asked about the deployment?"
    ↓
┌─────────────────┐     ┌─────────────────────┐
│  Semantic Path   │     │   Symbolic Path    │
│  embeddings →   │     │   filters →         │
│  top-50 vectors │     │   person=Dave,      │
│                 │     │   topic=deployment  │
│  cosine sim     │     │   time=7d           │
└────────┬────────┘     └──────────┬──────────┘
         │                          │
         └───── intersection ───────┘
                   ↓
           Confident recall
           Full context trail shown
```

### Why This Works

- **Symbolic path** catches exact matches regardless of wording
- **Semantic path** catches conceptual matches the symbolic path missed
- **Intersection** = only memories that satisfy both → high precision + high recall
- If semantic returns 40 results and symbolic returns 5, the intersection of 3-5 is highly reliable

### Failure Recovery

If intersection is empty:
1. Relax symbolic filters (drop time constraint)
2. Expand semantic top-K (50 → 100)
3. Return union of both, ranked by combined score
4. Never return nothing — at worst, return top-5 most likely candidates with confidence scores

---

## Section 3: MCP Server Architecture

### Overview

```text
Claude Desktop (MCP client)
    ↓ JSON-RPC over stdio
nima_mcp_server.py (Python MCP SDK)
    ↓ REST calls
NIMA API (localhost:8766)
    ↓
NIMA DB (memories_vec + memory_nodes)
```

### Two Modes

The MCP server runs in two transport modes:
1. **stdio mode** — for Claude Desktop and CLI tools (primary)
2. **HTTP mode** — for remote clients via the existing NIMA API

The server wraps the NIMA API, adding MCP protocol on top.

### Project Structure

```text
nima-core/
  mcp/
    __init__.py
    server.py          # MCP server entry point
    tools/
      __init__.py
      memorize.py      # store memory tool
      recall.py        # recall memory tool
      health.py        # health check tool
      forget.py        # delete memory tool
    schemas/
      memory.py        # Pydantic request/response schemas
    namespace/
      isolation.py     # user namespace management
    tests/
      test_server.py
      test_recall.py
      test_memorize.py
```

---

## Section 4: Tool Specifications

### Tool: `nima_memorize`

**Purpose:** Store a memory with guaranteed persistence

**Input:**
```json
{
  "text": "David discussed JWT auth migration with Nova on Saturday",
  "user_id": "david_dorta",
  "importance": 0.85,
  "tags": ["auth", "migration", "nova"],
  "session_context": "claude_desktop_afternoon"
}
```

**Output:**
```json
{
  "ok": true,
  "memory_id": "mem_7f3a9c",
  "stored_at": "2026-04-12T16:50:00Z",
  "semantic_confirmed": true,
  "dedup_hash": "a8f3e2c1..."
}
```

**Guarantees:**
- Returns `memory_id` only after DB write is committed
- If no `memory_id` returned → client retries
- Dedup hash prevents storing identical memory twice

---

### Tool: `nima_recall`

**Purpose:** Retrieve memories with 100% recall guarantee

**Input:**
```json
{
  "query": "auth migration conversation with Nova",
  "user_id": "david_dorta",
  "limit": 5,
  "tags": ["auth", "migration"],
  "time_range": "7d"
}
```

**Output:**
```json
{
  "ok": true,
  "query_id": "q_4b2e1a",
  "count": 2,
  "memories": [
    {
      "memory_id": "mem_7f3a9c",
      "text": "David discussed JWT auth migration with Nova on Saturday",
      "similarity": 0.94,
      "tags": ["auth", "migration", "nova"],
      "lobe": "coding",
      "stored_at": "2026-04-10T14:30:00Z",
      "confidence": "high"
    },
    {
      "memory_id": "mem_9d1b4f",
      "text": "Nova recommended using Passport.js for the auth migration",
      "similarity": 0.88,
      "tags": ["auth", "nova", "passport"],
      "lobe": "coding",
      "stored_at": "2026-04-09T10:15:00Z",
      "confidence": "high"
    }
  ],
  "search_metadata": {
    "semantic_candidates": 47,
    "symbolic_candidates": 3,
    "intersection_size": 2,
    "search_time_ms": 12.3
  }
}
```

**Key behavior:**
- Shows both semantic and symbolic paths for transparency
- Returns `confidence` per memory (high/medium/low based on intersection)
- `search_metadata` shows how the search was performed — no black box

---

### Tool: `nima_health`

**Purpose:** Confirm NIMA is alive before client relies on it

**Input:** (none)

**Output:**
```json
{
  "ok": true,
  "version": "2.0.0",
  "db_connected": true,
  "memory_count": 30501,
  "uptime_seconds": 864000
}
```

**Usage:** Client calls `nima_health` before `nima_memorize` to confirm NIMA is available.
If `health` fails, client queues memory locally and retries when health recovers.

---

### Tool: `nima_forget`

**Purpose:** Delete a specific memory by ID

**Input:**
```json
{
  "memory_id": "mem_7f3a9c",
  "user_id": "david_dorta"
}
```

**Output:**
```json
{
  "ok": true,
  "deleted": true,
  "memory_id": "mem_7f3a9c"
}
```

**Guarantees:**
- Only deletes memories belonging to the specified user (namespace isolation)
- Returns `deleted: true` only after DB row is removed
- Fails gracefully if memory doesn't exist

---

## Section 5: Namespace Isolation

### Why It Matters

NIMA must serve multiple clients (Lilu, Claude Desktop, future apps) without memory bleed:
- Lilu's memories should not appear in David's Claude Desktop recall
- David's memories should not appear in Lilu's recall
- Clean separation, enforced at the DB query level

### Implementation

Each memory has a `namespace` column (default: `lilu`).

```sql
-- Store
INSERT INTO memory_nodes (id, text, namespace, ...)
VALUES (?, ?, 'david_dorta', ...)

-- Recall
SELECT * FROM memory_nodes
WHERE namespace = 'david_dorta'  -- isolation at query level
  AND ...
```

### Default Behavior

- If no namespace specified in tool call → namespace = `default`
- Each MCP client registers with a unique `user_id` → maps to their namespace
- Lilu's hooks use `namespace = 'lilu'` automatically

---

## Section 6: Implementation Phases

### Phase 1: MCP Server Foundation

**Goal:** Minimal working MCP server with stdio transport

**Deliverables:**
- `nima_mcp_server.py` — MCP server entry point using `modelcontextprotocol`
- `nima_health` tool — confirms DB + API connectivity
- `nima_memorize` tool — stores memory, returns `memory_id`
- `nima_recall` tool — semantic-only search first pass
- Claude Desktop config entry for `nima-mcp` server

**Files:**
- `mcp/server.py`
- `mcp/tools/health.py`
- `mcp/tools/memorize.py`
- `mcp/tools/recall.py`
- `mcp/schemas/memory.py`

**Time:** 1-2 days

---

### Phase 2: Hybrid Recall Engine

**Goal:** Replace pure semantic recall with hybrid semantic + symbolic

**Deliverables:**
- Symbolic filter builder (tags, person, time, region, lobe)
- Intersection merge algorithm
- Confidence scoring per result
- `search_metadata` in recall output

**Files:**
- `mcp/tools/recall_hybrid.py` (new)
- `nima_core/cognition/hybrid_retriever.py` (new)

**Time:** 1-2 days

---

### Phase 3: Store Guarantees + Dedup

**Goal:** Every memorize returns confirmed receipt; no duplicate storage

**Deliverables:**
- Dedup hash per memory (SHA of text + namespace + timestamp hour)
- Store receipt with `memory_id` only after commit
- Local queue for failed stores — retry when health recovers

**Files:**
- `mcp/dedup/store_tracking.py`
- `mcp/queue/retry_queue.py`

**Time:** 1 day

---

### Phase 4: Memory Confirmation + Transparency

**Goal:** Every recall shows which memory matched, why, and confidence

**Deliverables:**
- Recall response shows match reasoning
- Tag/similarity/lobe shown per memory
- Low-confidence results flagged as "may be relevant"
- Client can ask "why did this match?" follow-up

**Files:**
- `mcp/tools/recall_with_context.py`

**Time:** 1 day

---

### Phase 5: Claude Desktop Integration + Testing

**Goal:** Full end-to-end test with Claude Desktop, real memory store + recall

**Deliverables:**
- `CLAUDE_DESKTOP_INTEGRATION.md` — step-by-step setup guide
- MCP config for Claude Desktop (`~/.config/claude/`)
- Test suite: store 10 memories, recall with different phrasings, verify 100% hit rate
- Benchmarks: store latency, recall latency, recall hit rate

**Time:** 1-2 days

---

## Section 7: Failure Handling

### Store Failures

```text
nima_memorize called
    ↓
API call to NIMA
    ↓
╔═══════════════════════╗
║ Success               ║ → return memory_id to client
╚═══════════════════════╝
    ↓ (failure)
Store in local retry queue (SQLite file)
    ↓
Return { ok: false, queued: true, memory_id: null }
    ↓
Health check runs every 5 min
    ↓
When NIMA recovers, drain retry queue
    ↓
Confirm each memory was stored → update local state
```

### Recall Failures

```text
nima_recall called
    ↓
API call to NIMA
    ↓
╔═══════════════════════╗
║ Success               ║ → return memories (hybrid results)
╚═══════════════════════╝
    ↓ (failure)
Return { ok: false, error: "NIMA unavailable", cached: [...] }
    ↓
If cached memories exist from recent stores, return them
Never return nothing — at minimum, return "couldn't reach NIMA, try again"
```

---

## Section 8: Success Metrics

| Metric | Target | How Measured |
|--------|--------|--------------|
| Store reliability | 100% — every memorize succeeds or is queued | Test suite: 100 consecutive stores |
| Recall hit rate | 100% — every stored memory is findable | Test suite: store 50 memories, query 50 different phrasings |
| Store latency | < 200ms p95 | Benchmark with 100 concurrent stores |
| Recall latency | < 150ms p95 | Benchmark with 100 concurrent queries |
| Namespace isolation | 0% bleed between namespaces | Test suite: store in A, query from B, confirm zero results |

---

## Section 9: Future Extensibility

Once the MCP server is running, adding features is straightforward:

| Feature | How to add |
|---------|--------|
| Memory expiration rules | Add `expires_at` field, scheduler prunes expired |
| Shared namespaces (team memory) | Add `shared_with` column, recall filters by permission |
| Memory versioning | On update, keep old version in `memory_versions` table |
| Audio memory capture | Add `nima_transcribe` tool → feed output to memorize |
| Webhook notifications | On memorize, fire webhook to external system |

---

## Section 10: Immediate Next Steps

1. **Check if `modelcontextprotocol` is installed**
   ```bash
   pip show modelcontextprotocol
   ```

2. **If not installed, add to pyproject.toml:**
   ```toml
   modelcontextprotocol = ">=0.1.0"
   ```

3. **Create MCP server file** — start with health tool as simplest first pass

4. **Test with Claude Desktop** — add to `~/.config/claude/claude_desktop_config.json`

5. **Build memorize/recall tools** once server skeleton works

---

*This document is HISTORICAL. See the banner at the top for current sources.*