# Independent and Federated Memory Model

## Purpose

Define a clean memory architecture for NIMA across multiple gateways where:

- each gateway owns its own memories
- each gateway remains fully functional on its own
- parent agents, subagents, and coding tools on a gateway can all access that gateway's local memory
- a higher-order federation layer can query all gateway memories in one shot without entangling writes

This is the intended architecture for `nima-hive` and related gateway-local `nima-memory` deployments.

---

## Core Principles

### 1. Local memory ownership is per gateway
Each gateway has its own memory store.

Examples:
- Nova gateway → Nova memory
- Lilu gateway → Lilu memory
- Knox gateway → Knox memory
- Pinky gateway → Pinky memory

These memories are **not intertwined at the gateway layer**.

### 2. Local writes, local truth
All writes happen to the gateway-local memory store only.

No subagent or tool should write directly into another gateway’s memory.
No federation layer should become the canonical write target.

### 3. Gateway-shared local read access
Within a gateway, the local memory service is shared by:
- the parent agent
- subagents
- coding agents / ACP harnesses
- local MCP/tool clients

This means child tools do not own separate independent memory stores by default. They read from the parent gateway’s local memory authority.

### 4. Federation is read-over-many, not write-over-many
The federation layer fans out queries across gateway-local memory instances and merges results.
It does not replace local memory ownership.

### 5. Local-first, federated-second
Default memory access should be:
1. local gateway memory first
2. federated memory only when broader context is needed

This preserves performance, resilience, and identity coherence.

---

## Architecture Overview

## Layer 1 — Gateway-local memory service
Each gateway runs one local `nima-memory` service.

Responsibilities:
- write memories for that gateway only
- answer local retrieval queries
- expose one local memory interface to the gateway’s agents/tools
- maintain local indexes / embeddings / retrieval state

### Consumers of the local memory service
Inside a gateway, all of these should use the same local memory endpoint:
- parent agent
- subagents
- coding agents / ACP runtimes
- helper tools / MCP clients
- local plugin or hook layers

### Why one local service per gateway
- simple operational model
- no duplicated memory stacks inside one gateway
- child tools inherit parent context naturally
- local memory still works when the network is unavailable

---

## Layer 2 — Federation layer
A separate federation service sits above all gateway-local memory services.

Responsibilities:
- maintain registry of gateway memory endpoints
- fan out one query to multiple gateways in parallel
- normalize and merge results
- deduplicate near-identical memories
- return source-attributed results

### Federation must not
- own the canonical write path
- mutate remote gateway memories as part of normal query execution
- erase source attribution

---

## Query Modes

### `local`
Query only the current gateway’s memory.

Use when:
- speed matters
- the question is clearly about the current gateway
- local continuity is preferred

### `federated`
Query all configured gateway memory services and merge results.

Use when:
- the answer may exist outside the current gateway
- cross-gateway recall is explicitly requested
- orchestration-level intelligence is needed

### `hybrid`
Query local memory first, then widen to federation if:
- local recall is empty
- local confidence is too low
- policy says broader recall is allowed

Recommended default for top-level agents.

---

## Gateway Registry Contract

The federation layer should use an explicit registry.

Example shape:

```json
{
  "gateways": [
    {
      "gateway_id": "nova",
      "label": "Nova",
      "memory_url": "http://127.0.0.1:9766/sse",
      "enabled": true,
      "priority": 100,
      "tags": ["primary", "local"]
    },
    {
      "gateway_id": "lilu",
      "label": "Lilu",
      "memory_url": "http://100.79.171.119:9766/sse",
      "enabled": true,
      "priority": 80,
      "tags": ["remote"]
    }
  ]
}
```

### Required fields
- `gateway_id`
- `memory_url`
- `enabled`

### Useful optional fields
- `priority`
- `tags`
- `timeout_ms`
- `auth_mode`
- `description`

---

## Result Schema

Federated responses should preserve provenance.

Example result item:

```json
{
  "gateway_id": "nova",
  "memory_id": "mem_123",
  "score": 0.91,
  "timestamp": "2026-03-31T12:00:00Z",
  "content": "Relevant memory text...",
  "metadata": {
    "agent": "stella",
    "topic": "workflow",
    "source": "local-memory"
  }
}
```

### Required fields
- `gateway_id`
- `memory_id`
- `score`
- `content`

### Why provenance matters
Without `gateway_id`, federation becomes a blur instead of a network of distinct minds.

---

## Merge / Ranking Rules

The federation layer should:

1. query all enabled gateways in parallel
2. enforce per-gateway timeout
3. ignore dead/unreachable gateways without failing the whole query
4. normalize scores to a common scale
5. sort by:
   - score
   - recency
   - source priority
6. deduplicate obviously identical results
7. preserve source attribution in the final output

### Recommended simple ranking

```text
final_score = normalized_similarity * 0.7 + recency_weight * 0.2 + source_priority * 0.1
```

This can be refined later.

---

## Failure Handling

### Local mode
If local memory is down:
- return clear local-memory-unavailable error
- do not silently pretend success

### Federated mode
If one remote gateway fails:
- log warning
- exclude it from results
- continue with surviving gateways

### Hybrid mode
If local fails:
- optionally fall back to federation if policy allows
- mark response as degraded

---

## Install / Upgrade Model

## Local gateway install
Each gateway should install one local memory service.

Install/upgrade scripts should:
1. create/verify local runtime env
2. create/verify local memory DB path
3. install required dependencies
4. create/update local memory config
5. optionally register the gateway in a federation registry

## Federation install
Federation can be installed separately and later.

Initial implementation can be a thin query layer with:
- registry file
- fan-out client
- merge logic
- smoke test

This is sufficient before building richer orchestration on top.

---

## Wiring Child Tools to Parent Memory

This is critical.

Inside one gateway, subagents and coding tools should default to the parent gateway’s local memory service.

### Required behavior
- no separate per-tool memory config by default
- no direct federated writes
- default read path = local gateway memory
- optional federated expansion only when explicitly requested or policy-triggered

### Practical implementation
Use one shared config surface for local tools:

```env
NIMA_MEMORY_MODE=local
NIMA_MEMORY_LOCAL_URL=http://127.0.0.1:9766/sse
NIMA_MEMORY_FEDERATION_URL=http://127.0.0.1:9770/sse
NIMA_MEMORY_DEFAULT_SCOPE=local
```

Then:
- agents/tools read local URL by default
- federation URL is optional and secondary

---

## Suggested Config Model

### Gateway-local config

```env
NIMA_MEMORY_MODE=local
NIMA_MEMORY_LOCAL_URL=http://127.0.0.1:9766/sse
NIMA_MEMORY_DEFAULT_SCOPE=local
NIMA_GATEWAY_ID=nova
```

### Federation config

```env
NIMA_MEMORY_FEDERATION_URL=http://127.0.0.1:9770/sse
NIMA_MEMORY_DEFAULT_SCOPE=hybrid
NIMA_MEMORY_REGISTRY=/path/to/nima-memory-registry.json
```

---

## Recommended Implementation Order

### Phase 1 — Local memory authority
- one local gateway-shared memory service per gateway
- all local subagents/tools read from it
- verified local retrieval contract

### Phase 2 — Federation skeleton
- registry
- fan-out query
- merge/rank response
- timeout/degrade logic

### Phase 3 — Hybrid policy layer
- local-first, federated-second behavior
- confidence-based widening
- policy and trust rules

### Phase 4 — Rich orchestration
- selective federation
- role-aware memory expansion
- cross-gateway intelligence workflows

---

## Non-Goals

This model explicitly does **not** do the following at first:
- no global shared write store
- no automatic write replication across gateways
- no memory entanglement at the gateway layer
- no hidden source blending

Those would damage independence and make debugging harder.

---

## Final Recommendation

The correct design is:

- **one gateway-local memory service per gateway**
- **shared by parent + subagents + coding tools within that gateway**
- **one separate federation layer above**
- **local writes only, federated reads optional**

That preserves:
- autonomy
- resilience
- provenance
- and cross-gateway intelligence when needed.
