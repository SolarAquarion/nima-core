# NIMA Federation RFC

**Status:** Defaults accepted on Q1–Q7 (see §11). PR2 (namespace
fail-closed) and PR4 (federation protocol primitives) can develop
in parallel — PR4 implementation work is NOT blocked on PR2
development. However, **PR4 cannot MERGE until PR2 has merged**,
because federated retrieval at the hub relies on every node's
RRF retriever honoring the namespace filter in SQL. The
parallel-development / gated-merge distinction is the same
policy enforced in §10 Phase 1 and §11's review checklist.
Ready to carve PR4 out of §10 Phase 3 into a concrete
implementation plan.
**Date:** 2026-04-13
**Related:**
- `.omc/plans/ralplan-nima-mcp-consolidation.md` (PR1 shipped as #255
  commit `41d09c1`; PR2 in progress)
- `docs/CLAUDE_DESKTOP_INTEGRATION.md` (leaf-node setup for the MCP
  surface, shipped with PR1)
- `docs/MCP_INTEGRATION_PLAN.md` (historical — original single-node
  framing)

---

## 1. Problem Statement

NIMA today is a single-node memory system. Its cognitive architecture
(Hebbian graph, dream consolidation, precognitions, cortical filter,
temporal narrative synthesis) derives value from **volume of captured
memories** — the more the graph sees, the more useful its emergent
signals become. That volume is produced naturally by hook-driven
capture in the OpenClaw Claude Code plugin, which fires on every
turn. It is **not** produced naturally by MCP-driven capture from
clients like Claude Desktop, where saves are agent-initiated and
sparse.

This creates a product gap: users who can only use Claude Desktop
(or any other MCP-only client) cannot benefit from the cognitive
architecture at their own volume, because their local node never
accumulates enough signal to make Hebbian/dreams/precognitions
useful.

**Federation resolves this gap.** By connecting multiple NIMA nodes
into a mesh over a private network, the cognitive architecture can
run against aggregate volume at a central hub while individual leaf
nodes stay local-first and sovereign. A Claude Desktop customer's
leaf node contributes a small stream of local memories and receives
the richer recall signal of the entire federation when querying.

## 2. Goals

1. **Local-first write path.** A leaf node's `nima_memorize` call
   completes against local SQLite with **p50 < 100ms, p95 < 150ms**
   in the warm-cache case, with zero network dependency on the hub
   being reachable. Cold-start embedding (first call after process
   boot or a model swap) is allowed to exceed this budget — the
   single ollama model-load penalty is ~500-900ms and lives outside
   the SLO. Background sync to the hub is decoupled from
   user-visible latency. PR3's measured baseline (see
   `tests/test_pr3_async_enrichment.py`): 56 / 76 / 112 ms warm,
   ~850 ms cold.
2. **Federation-augmented recall.** A leaf node's `nima_recall`
   returns both local memories and memories from other nodes in the
   caller's authorized group set, with explicit visibility into
   which came from where.
3. **Leaf sovereignty.** Each leaf owns its local data, controls
   what it shares with the federation, and can leave the federation
   without data loss.
4. **Hub as thinking engine.** The hub runs the Full tier of NIMA
   (LLM extraction, dreams, precognitions, temporal narrative
   synthesis) against the aggregate of all federated memories and
   makes the enriched signal available back to leaves at query time.
5. **Offline degradation.** When a leaf is offline or the hub is
   unreachable, `nima_recall` still works using only the local node's
   data, with `search_metadata` signaling the degraded state so
   downstream consumers can caveat their answers.
6. **Cryptographic group isolation.** A leaf cannot read memories
   belonging to a group it has not been admitted to, and cannot spoof
   group membership to the hub.

## 3. Non-Goals

- **Full mesh peer-to-peer.** Leaves talk only to the hub. Leaves
  do not discover or query each other directly. If two leaves need
  to share memories, they do so through the hub. (Full mesh is
  deferred indefinitely — it adds fanout complexity without a
  matching win for the current customer shape.)
- **CRDT-based conflict resolution.** We assume memories are
  append-only. Edits to existing rows are out of scope for v1;
  `nima_forget` deletes and a re-memorize creates a new row.
- **Public internet exposure.** The hub and all leaves live on a
  private network (Tailscale or WireGuard or equivalent). Nothing
  in this RFC assumes TLS certificate validation against public CAs
  or NAT traversal — the private network handles both.
- **Multi-tenancy at the hub.** One hub serves one federation.
  Multiple disjoint federations run multiple hubs. Scale-out at the
  hub is a future problem.
- **Replacing the OpenClaw Claude Code plugin hook path.** Hook-
  driven capture remains the ambient-memory product. Federation is
  orthogonal: a hook-using node is just another leaf that happens to
  produce high volume. MCP-only clients like Claude Desktop become
  viable as *small-volume* leaves in the same federation.

## 4. Topology

```text
                    ┌──────────────────────────────┐
                    │  HUB NIMA (Full tier)        │
                    │  - Aggregate index           │
                    │  - Dreams / Hebbian /        │
                    │    precognitions on union    │
                    │  - LLM extraction pipeline   │
                    │  - Group membership registry │
                    └──────────────┬───────────────┘
                                   │ Tailscale + signed JWTs
                   ┌───────────────┼───────────────┐
                   │               │               │
         ┌─────────▼──────┐ ┌──────▼──────┐ ┌──────▼───────┐
         │ LEAF A         │ │ LEAF B      │ │ LEAF C       │
         │ Lilu laptop    │ │ Customer    │ │ Homelab      │
         │ Claude Code +  │ │ Mac, Claude │ │ Claude Code  │
         │ hooks (high    │ │ Desktop     │ │ hooks        │
         │ volume)        │ │ only (low   │ │              │
         │ Semantic tier  │ │ volume)     │ │ Semantic or  │
         │ + LLM extract  │ │ Semantic    │ │ Full tier    │
         │ optional       │ │ tier        │ │              │
         └────────────────┘ └─────────────┘ └──────────────┘
```

**Topology decisions (locked):**

- **Hub-and-spoke.** One hub, N leaves. No leaf-to-leaf traffic.
- **Private network.** Tailscale (or WireGuard) provides layer-3
  identity. The hub and every leaf has a stable Tailscale name and
  only accepts connections from tailnet peers.
- **Standardized embeddings.** Every node, hub or leaf, runs
  `ollama pull nomic-embed-text` and uses it for all embeddings. No
  other embedding model is supported. This guarantees vector-space
  coherence across the federation without runtime re-embedding.
- **Leaves run Semantic tier by default.** Local vec0 + FTS5 +
  graph retrieval, no LLM extraction. A leaf *may* opt into Full
  tier if it has a local LLM provider configured — typically only
  happens on high-volume nodes that want local-only private
  enrichment for some memories.
- **Hub runs Full tier always.** The hub is the one node that is
  guaranteed to have LLM extraction, dream consolidation, Hebbian
  reinforcement, and precognition mining running at volume.

## 5. Data Flow

### 5.1 Write path (memorize)

```text
Claude Desktop on customer's Mac
     │ nima_memorize(text, user_id="customer", ...)
     ▼
Local MCP server
     │ POST /memorize to http://localhost:8766
     ▼
Local FastAPI (leaf)
     │ 1. Persist to local memory_nodes with
     │    namespace=user_id, extraction_status='pending',
     │    embedding=None initially
     │ 2. Compute embedding via ollama nomic-embed-text (sync,
     │    warm: ~50-80ms; cold model load: ~500-900ms one-time)
     │ 3. Write embedding into memories_vec
     │ 4. Return memory_id to MCP client
     │    (warm-cache p50 < 100ms, p95 < 150ms — matches
     │     §2 goal 1. Cold start exceeds the SLO and is
     │     documented as a one-time penalty, not a violation.)
     ▼
    [async background]
     │ Federation sync daemon
     │ picks up rows where federation_sync_status='pending'
     │ and pushes to hub
     ▼
POST /federation/ingest on hub
     │ Payload: {memory_id_local, user_id, namespace, text,
     │           embedding_blob, created_at, jwt_token}
     │
     │ Hub verifies jwt_token signature + user_id binding
     │ Hub writes row into its own memory_nodes with:
     │   - namespace = user_id (preserved from leaf)
     │   - origin_node = leaf node id
     │   - origin_local_id = memory_id_local
     │   - federation_source = true
     │   - extraction_status = 'pending'
     │
     │ Hub's extraction worker picks up pending rows
     │ and runs LLM extraction (entities, relationships,
     │ cortical classification, summarization) against them.
     │
     │ Hub's dreams/Hebbian/precognition daemons see the
     │ new row in their next pass.
     ▼
    [returning to leaf]
Hub responds 200 with hub_memory_id
     │
     ▼
Leaf's sync daemon
     │ Updates local memory_nodes row:
     │   federation_sync_status='synced'
     │   hub_memory_id=<returned id>
```

**Key properties:**

- The user-visible `nima_memorize` never blocks on the hub. The
  customer can use NIMA on a plane, and the sync fires whenever
  Tailscale comes back.
- Embeddings are computed locally at write time on every node,
  using the same model, so the embedding lives in the same vector
  space as every other federation memory without re-embedding at
  the hub.
- Extraction is deferred even on the leaf — the leaf writes only
  the raw row and the embedding synchronously. LLM extraction
  happens at the hub on the hub's copy, not on the leaf's.
- The leaf preserves `federation_sync_status` per row so it can
  retry failed syncs and avoid double-pushing.

### 5.2 Read path (recall)

```text
Claude Desktop on customer's Mac
     │ nima_recall(query, user_id="customer", ...)
     ▼
Local MCP server
     │ POST /retrieve to http://localhost:8766
     ▼
Local FastAPI (leaf)
     │ 1. Resolve local namespace set:
     │    namespaces_local = resolve_read_namespaces("customer")
     │    → {"customer"} ∪ {groups customer belongs to}
     │    (groups come from a local cache of the hub's group table)
     │ 2. Launch hub fan-out and local retrieve IN PARALLEL:
     │    - POST /federation/retrieve to hub with
     │        {query, namespaces_local, jwt_token, top_k}
     │      on an asyncio task with a short timeout (~200ms).
     │    - Run local retrieve with namespace filter on the main
     │      path concurrently.
     │ 3. Race: if the hub task returns in time, merge both
     │    result sets via RRF (local scores get a small boost
     │    to favor recency of the user's own writes). If the
     │    hub task times out or raises, drop it and return
     │    local-only with federation_status='hub-degraded'.
     │    No serial reachability probe — the hub request
     │    itself is the probe, so we avoid the extra
     │    round-trip.
     │ 4. Return merged (or local-only) top_k with
     │    search_metadata indicating federation_status:
     │    "complete" | "local-only" | "hub-degraded"
```

**Key properties:**

- Recall is local-first: if the hub is down, the customer still
  gets answers from their own local memories. `search_metadata`
  signals the degraded state so the model (or UI) can caveat the
  answer.
- Namespace resolution uses a **cached** copy of the group table.
  The cache refreshes every 5 minutes from the hub (or is pushed
  on change). Stale by up to 5 minutes is acceptable for group
  membership changes.
- The hub applies its own authorization check against the
  presented JWT before running the query. A leaf cannot read groups
  it isn't in, even if it lies about `namespaces_local`.
- Parallel local+hub queries under a fixed budget keep p95 latency
  within MCP's tolerance. If the hub is slow, drop its contribution
  and return local-only.

### 5.3 Delete path (forget)

```text
nima_forget(memory_id, user_id) on leaf
     │
     ▼
Leaf verifies local ownership:
  DELETE FROM memory_nodes
  WHERE id = ? AND namespace = ?
     │
     ▼
If the row had hub_memory_id set:
  async POST /federation/forget to hub
    {hub_memory_id, jwt_token}
  Hub verifies JWT, deletes from its copy,
  triggers re-run of affected dreams/Hebbian edges
  (background, not blocking the leaf's response)
```

**Key properties:**

- Delete is local-sync, hub-async. If the hub is offline, the leaf
  still succeeds. A pending-delete queue on the leaf retries until
  the hub confirms.
- Hub-side cascade: deleting a memory should invalidate any Hebbian
  edges touching it and trigger a minor recomputation of dream
  insights that referenced it. Most of this can be lazy — the next
  scheduled dream consolidation pass sees the missing row and
  adapts.

## 6. Identity and Trust

### 6.1 Node identity

Every NIMA node, hub or leaf, has:

- A **node_id**: stable string, picked at install time
  (`customer-mac`, `lilu-laptop`, `homelab-01`). Unique within a
  federation.
- A **keypair**: Ed25519. The private key lives in
  `~/.nima/federation/node.key` with 0600 permissions. The public
  key is registered at the hub during admission.
- A **Tailscale identity**: the hub's Tailscale ACL restricts
  which tailnet peers can reach `http://nima-hub:8766`. Belt and
  suspenders alongside the application-layer identity.

### 6.2 Group membership

The hub owns the authoritative `user_groups` table:

```sql
CREATE TABLE user_groups (
  user_id TEXT NOT NULL,         -- node's user_id / namespace
  group_namespace TEXT NOT NULL, -- group identifier
  role TEXT DEFAULT 'member',    -- 'member' | 'admin' | 'readonly'
  joined_at INTEGER,             -- Unix epoch (ms), matches the
                                 -- existing NIMA convention used
                                 -- by memory_nodes.timestamp etc.
  PRIMARY KEY (user_id, group_namespace)
);
```

The hub exposes:

- `POST /federation/admit` — admin-only, adds a new node to a
  group. Returns a signed JWT the new leaf uses to prove
  membership.
- `POST /federation/revoke` — admin-only, removes a node from a
  group and invalidates its JWTs (adds to revocation list).
- `GET /federation/groups` — authenticated, returns the groups the
  caller is a member of. Leaves cache this response for 5 minutes.

### 6.3 JWT format

Every leaf → hub request carries a signed JWT in a header:

```text
Authorization: Bearer <jwt>

Payload:
{
  "iss": "nima-hub",
  "sub": "customer-mac",              // node_id
  "user_id": "customer",              // the leaf's namespace
  "groups": ["customer", "team-acme"], // authorized read set
  "exp": 1712345678,                   // 5 min in the future
  "jti": "uuid4"
}
```

JWTs are signed by the **hub's** private key, not the leaf's. The
leaf presents the JWT it received at admission. Short TTL (5 min)
means revocation is near-immediate without a distributed revocation
list — the leaf has to hit the hub to refresh, and the hub refuses
refresh for revoked nodes.

The leaf's own Ed25519 keypair is used only during admission to
prove the leaf controls the node_id it claims. After admission, the
hub-signed JWT is all that matters for API calls.

### 6.3.1 JWT refresh contract (normative)

The 5-minute TTL means every leaf must proactively refresh its
JWT before expiry. The refresh flow is intentionally simple —
one endpoint, one payload, deterministic failure modes:

**Endpoint:** `POST /federation/token/refresh`

**Caller auth:** the leaf presents its current JWT in the
`Authorization: Bearer <jwt>` header. If the current JWT is
within 60 seconds of expiry OR already expired by <= 30
seconds, the hub accepts it for refresh (grace window). If it's
been expired for more than 30 seconds, the leaf must re-sign an
admission proof with its Ed25519 keypair and hit the full
admission path instead — refresh is for warm-token rotation,
not for reviving a long-dead session.

**Request body:** empty. The leaf's identity is entirely
derived from the verified JWT (node_id from `sub`, groups from
`groups`). No caller-supplied user_id or group fields are
trusted on this endpoint, matching §7.3's rule about
`/federation/*`.

**Trigger rules:**

- **Scheduled refresh:** leaves poll with a refresh request
  when the current JWT's `exp` is within 60 seconds of now.
  Successful refresh returns a new 5-minute JWT which replaces
  the cached one.
- **On-demand refresh:** if a federation API call returns
  401 with `{"error": "token_expired"}`, the leaf retries once
  after a refresh. No other retry-on-401 is allowed (prevents
  refresh loops against a revoked node).
- **Startup refresh:** after a process restart, the leaf
  immediately calls refresh if its cached JWT has < 2 minutes
  remaining. If the cache is completely empty, the leaf must
  re-admit via the admission path.

**Success response:**

```json
{
  "jwt": "<new 5-min hub-signed token>",
  "exp": 1712346000
}
```

**Failure responses:**

- `401 {"error": "token_expired", "retry_after": 0}` — JWT is
  too old for refresh (>30s past expiry). The leaf MUST fall
  back to the admission path, not loop on refresh.
- `403 {"error": "revoked"}` — the node has been removed from
  all groups. The leaf enters persistent `local-only` mode,
  stops attempting federation calls, and logs an alert for the
  admin. No backoff retry — the node is dead to the federation
  until re-admitted.
- `503 {"error": "hub_unavailable", "retry_after": N}` —
  transient hub/network failure. The leaf retries with
  exponential backoff (base 1s, max 60s) while staying in
  `local-only` mode.

**Rotation behavior:** each successful refresh issues a fresh
`jti` and extends `exp`. The hub maintains a short-lived
window (60 seconds) during which both the old and new JWT are
accepted, so in-flight requests that started with the old
token don't fail mid-call. The leaf does NOT cache multiple
tokens simultaneously — it replaces the cached token atomically
on successful refresh.

**Revocation handling:** `POST /federation/revoke` (admin-only,
§6.2) adds the target node to a revocation list. The refresh
endpoint checks this list on every call and returns 403 for
revoked nodes regardless of token freshness. The TTL + check
combination means revocation propagates in at most 5 minutes
(the TTL of any in-flight token) without needing a distributed
revocation cache.

### 6.4 Trust boundary summary

- **Network layer:** Tailscale ACL. Only tailnet peers reach the
  hub.
- **Transport:** HTTP over Tailscale's encrypted mesh. No
  application-level TLS needed inside the private network.
- **Application auth:** Signed JWT from the hub, presented on every
  request. JWT binds `user_id` to `groups` to `node_id`.
- **Authorization:** Hub enforces `namespace IN (groups from JWT)`
  on every query. The leaf's claimed namespace set is ignored if it
  doesn't intersect the JWT's groups.

## 7. Cognitive Layer Behavior

This is where federation gets philosophically interesting.

### 7.1 Hebbian edges

**Rule:** Hebbian edges are **node-local**. Edges never replicate.

Rationale: co-activation is an event, not a fact. The hub sees the
union of all memories but never sees a leaf's recall events — so
the hub cannot learn from leaf-local retrieval patterns. Similarly,
a leaf has no visibility into the hub's retrieval patterns. Mixing
their Hebbian graphs would conflate signal from different contexts.

Each node's Hebbian graph reflects *that node's local view of
co-activation within its authorized memory set.* Different leaves
will have different Hebbian subgraphs over the same underlying
memories, because they access different subsets and use them
differently. That's correct.

The hub has its own Hebbian graph over the aggregate. It reflects
the hub's pseudo-retrieval patterns from dream consolidation,
precognition mining, and direct `/federation/retrieve` calls from
leaves. This is a distinct graph from any leaf's and gets used for
hub-level cognitive tasks like detecting cross-federation patterns.

**Wire format:** nothing Hebbian is ever transmitted between nodes.

### 7.2 Dreams and consolidation

**Rule:** Dreams run on each node independently against its local
view. Hub-level dreams operate on the federation aggregate. Dream
insights produced at the hub are readable by leaves as a distinct
memory type, tagged `origin_node=hub` and `namespace=<the group
the insight pertains to>`.

Rationale: a leaf's dream pass should consider only memories it can
read, which includes both local memories and memories synced down
from the hub for its groups. The hub's dream pass sees everything
and produces insights at the scale of the whole federation, which
are genuinely different from any single leaf's insights.

When a leaf renders dream insights to the user, it blends local
insights (from its own dream pass) and hub insights (pulled from
the hub on query), with provenance.

**Wire format:** dream insights from the hub are pulled on demand
via `/federation/retrieve` alongside regular memories. They are
stored in the local leaf's `nima_insights` table with
`origin_node='hub'` so they don't get re-synced up.

### 7.3 Precognitions

**Rule:** Precognitions are hub-only. Leaves do not run precognition
mining.

Rationale: precognitions are fundamentally statistical —
detecting a pattern requires observing it enough times. A leaf
rarely has enough volume to see patterns reliably. The hub, seeing
the union of all federation memories, has the statistical power.

Leaves pull precognitions relevant to their groups on demand, same
mechanism as dream insights. The precognition is computed at the
hub and rendered at the leaf.

**Wire format:** `GET /federation/precognitions` returns the current
precog predictions authorized for the caller's JWT-bound groups.
The hub derives the caller identity strictly from the signed JWT
claims (`sub` / `user_id` / `groups` — see §6.3), NOT from any
query parameter or request body field. Caller-supplied user
identifiers on this endpoint are rejected. This rule applies to
every `/federation/*` endpoint: identity is always taken from the
verified JWT, never from untrusted request input. See §6.3 for
the full JWT claim format and §6.4 for the trust boundary.

### 7.4 Cortical filter

**Rule:** Cortical classification (lobe / region / cortex) is
computed at **write time** where LLM extraction runs. For leaves on
Semantic tier, classification happens at the hub when the leaf's
memory is synced up. The hub then writes the classification back
to the leaf on next sync pull.

Rationale: brain-spatial classification benefits from the hub's
broader context (it knows what other wings/regions exist across
the federation) and from the hub's guaranteed LLM availability. A
Semantic-tier leaf can still use the classification for filtering
at recall time — it just didn't compute it itself.

**Wire format:** the leaf's sync daemon pulls classification updates
as part of its regular sync cycle.

### 7.5 Temporal narrative synthesis

**Rule:** Runs at the hub on demand or on a schedule. Narratives are
tagged with the group namespace they pertain to and pulled by
leaves at query time.

Rationale: narrative synthesis is expensive and benefits from the
hub's aggregate view. No reason to duplicate work at each leaf.

## 8. Dedup Across Nodes

**Problem:** two leaves independently capture the same content (e.g.
the customer and Lilu are in the same Zoom and both flag a decision
with `remember:`).

**Rule (v1):** no cross-node dedup. Each leaf's memory is its own
row at the hub, with distinct `origin_node` attribution. The same
content appears twice in the hub's memory_nodes with different
namespaces.

Rationale: cross-node dedup requires deciding whose copy is
canonical, which is a policy question that probably has multiple
right answers depending on context. Shipping nothing is better than
shipping the wrong thing here.

**v2 status (2026-04-14, PR #272 — shipped):** read-path semantic
near-dedup is live in `POST /federation/retrieve`. The hub still
stores both rows in `memory_nodes` — no clustering table, no
schema change — and collapse happens after RRF ranking on the way
out. Each `RetrieveResult` carries `duplicate_count` and
`duplicate_origins` so the leaf UI can render "one fact, N sources"
provenance. Knobs live in `nima_core.config`:
`NIMA_FEDERATION_DEDUP_ENABLED` (default on),
`NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD` (0.92),
`NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER` (2 — widens fetch so the
post-dedup trim still returns `top_k` results). Fail-open on
missing/malformed embeddings; dedup exceptions never break
retrieval. Observability bolts onto the existing metrics scrape
(see §10 Phase 4). A future v3 could still add a persistent
`memory_cluster` table if users want merged views at the write
path, but that's not shipped and not currently planned.

## 9. Offline and Degraded Modes

### 9.1 Leaf offline (no hub reachable)

- `nima_memorize`: succeeds locally. Row marked
  `federation_sync_status='pending'`. Sync daemon retries
  indefinitely until hub returns 200.
- `nima_recall`: returns local results only. `search_metadata`
  reports `federation_status='local-only'`. The model sees the
  caveat and can tell the user "I'm offline from the federation."
- `nima_forget`: succeeds locally. Row marked
  `federation_forget_pending=true`. Sync daemon syncs deletions
  when the hub is reachable.

### 9.2 Hub offline (all leaves degraded)

- Each leaf operates as in "leaf offline" above.
- Hub comes back: sync daemons drain pending writes and deletes in
  FIFO order per leaf. Parallelism is per-leaf, not global, to
  avoid thundering herd on the hub after a long outage.

### 9.3 JWT expiry during offline window

- Leaf's cached JWT expires while the hub is unreachable.
- Leaf continues to serve local recall with JWT-missing metadata.
- When the hub comes back, leaf refreshes the JWT and resumes
  federated recall.
- If the JWT refresh fails (leaf revoked), leaf enters "local-only
  forever" mode and logs an alert for the admin.

## 10. Implementation Phases

### Phase 1: PR2 — Namespace fail-closed (parallel with Phase 3)

Per the parallelization decision, PR2 and PR4 (§10 Phase 3) develop
concurrently rather than in strict sequence. **PR4 must not merge
until PR2 has merged**, however — federation without per-signal
namespace enforcement in the RRF retriever is inherently unsafe,
because a federated query at the hub fans out to every leaf's
authorized set and must trust each leaf's retriever to honor the
namespace filter for real.

PR2 scope unchanged from the ralplan:

- Namespace filter on every SQL-issuing retriever (see ralplan
  PR2 step 5)
- `resolve_read_namespaces(user_id) → Set[str]` resolver
- `user_groups` table (schema is live, empty for v1 but the
  federation leans on this primitive)
- Dedup hash on `/memorize`
- All the test harnesses from ralplan AC 11-14

PR1 shipped a post-retrieval namespace filter as a minimum safety
net. PR2 replaces that with a fail-closed per-signal filter in the
SQL of every retriever (`_retrieve_vector`, `_retrieve_response_patterns`,
`_retrieve_emotional`, `KeywordRetriever`, `GraphRetriever`). The
set-based resolver introduced here is exactly the primitive
federation uses — when a leaf queries the hub, the hub's
`namespaces_local` set is sourced from `resolve_read_namespaces`
backed by the hub's `user_groups` table.

### Phase 2: PR3 — Async enrichment split (new)

Makes `nima_memorize` fast enough for MCP and for federation sync.

- `/memorize` returns as soon as the row is persisted and the
  embedding is computed. LLM extraction moves behind a background
  worker that drains `extraction_status='pending'` rows.
- Worker is idempotent and retryable. Failed rows go to
  `extraction_status='failed'` with error recorded and stay
  FTS/vec-searchable on the raw text.
- Worker is shared between hub and leaf tiers: on Semantic leaves
  it's a no-op (no LLM configured); on Full-tier leaves and the
  hub it runs the full extraction pipeline.
- Ollama dependency is now mandatory and checked at startup by
  default. If `ollama pull nomic-embed-text` has not been run,
  NIMA refuses to boot with a clear error message. This is the
  right default for every NIMA node (federation or standalone)
  because sync embedding at write time is load-bearing for
  single-node retrieval quality — without it, a just-written
  memory is not vec-searchable until a background task lands.
  CI environments and tests that don't need real embeddings
  can opt out via `NIMA_REQUIRE_OLLAMA=0`, which downgrades the
  check to a warning and lets the server start. The opt-out
  exists for test environments; federation leaves and hubs
  should always leave the check enabled.

### Phase 3: PR4 — Federation protocol primitives (new)

Minimal viable federation: hub + 2 leaves, same tailnet, write +
read paths working end to end.

- New module `nima_core/federation/`:
  - `sync_daemon.py` — background worker that pushes pending rows
    from leaves to the hub, pulls classification updates and
    deletions back
  - `hub_endpoints.py` — `/federation/ingest`, `/federation/retrieve`,
    `/federation/forget`, `/federation/admit`, `/federation/revoke`,
    `/federation/groups`, `/federation/token/refresh`
  - `jwt.py` — Ed25519 keypair management, JWT signing and
    verification, revocation list
  - `resolver.py` — hub-backed group resolution with 5-minute
    local cache
- Schema additions on `memory_nodes`:
  - `origin_node TEXT` (null for local memories)
  - `origin_local_id INTEGER` (null for local memories)
  - `federation_sync_status TEXT DEFAULT 'local'` (local | pending |
    synced | failed)
  - `federation_forget_pending INTEGER DEFAULT 0`
  - `hub_memory_id INTEGER` (null until synced)
- Schema additions on the hub:
  - `user_groups` table (already in PR2)
  - `admission_keys` table — maps node_id to registered Ed25519
    public keys and status (active | revoked)
- Configuration:
  - New env vars: `NIMA_FEDERATION_ROLE` (hub | leaf | disabled),
    `NIMA_FEDERATION_HUB_URL`, `NIMA_FEDERATION_GROUP`,
    `NIMA_FEDERATION_NODE_ID`
  - Per-node `~/.nima/federation/node.key` created on first boot
    when role=leaf
- Tests:
  - `tests/federation/test_sync_daemon.py` — local write, hub
    ingest, round-trip
  - `tests/federation/test_namespace_enforcement.py` — leaf
    claims a group it isn't in, hub returns empty
  - `tests/federation/test_offline_degradation.py` — hub down,
    leaf operates local-only, hub up, sync drains
  - `tests/federation/test_jwt_refresh.py` — expired JWT is
    refreshed on next call
  - `tests/federation/test_hub_retrieve.py` — leaf query hits hub,
    receives filtered results, merges locally

### Phase 4: PR5 — Customer rollout (new)

- Provisioning script: `scripts/federation_provision_leaf.py` that
  walks a new node through Tailscale check, ollama check,
  nomic-embed-text pull, node_id/keypair generation, admission
  against the hub, first sync test.
- Rollback doc: how to remove a leaf from the federation and
  preserve its local data as a standalone backup.
- Monitoring: hub-side metrics for
  `federation_sync_rows_pending{leaf_id}`,
  `federation_retrieve_latency_ms`,
  `federation_auth_failures_total{reason}`.
- Customer onboarding runbook in
  `docs/federation/customer-onboarding.md`.

### Phase 5: PR6 — Hub-side cognitive enhancements (new)

Turn on the full cognitive architecture at the hub, now that it has
volume.

- Dreams run on federation aggregate on schedule *(deferred — see
  Phase 6)*
- Precognition mining runs on federation aggregate *(deferred — see
  Phase 6)*
- **Temporal narrative synthesis — shipped 2026-04-14 (PR #273)** as
  `POST /federation/narrative`. Pulls a JWT-scoped, time-windowed
  slice of aggregated `memory_nodes` (optionally RRF-ranked by
  query), feeds the single-node `TemporalNarrativeSynthesizer`, and
  returns a `NarrativeArc` with per-leaf provenance (`beats_by_origin`).
  Never 500s: `federation_status` degrades to `hub-degraded` or
  `insufficient_data` on any failure. Metrics:
  `federation_narrative_requests_total{status}` and
  `federation_narrative_latency_ms`.

### Phase 6 and beyond (deferred)

- **Semantic near-dedup at the hub** — *shipped 2026-04-14 (PR #272)*.
  Read-path only; see §8 for the v2 description.
- Dreams on federation aggregate — requires the hub to either
  replicate leaf uncertainty/volatility signals or accept pre-baked
  dream artifacts from leaves, neither of which is free.
- Precognition on federation aggregate — requires a hub-side
  per-user action history that does not exist today.
- Multi-hub federation (federation of federations)
- Hebbian edge sharing policies (out of scope today — see §7.1)
- Leaf-to-leaf direct queries (full mesh, see §3 non-goals)

## 11. Open Questions — All Defaults Accepted

All 7 questions below were reviewed and the proposed defaults were
accepted as the v1 federation policy. The original question/answer
framing is preserved for audit; each question now carries a
**RESOLVED** marker noting the accepted default.

### Q1: What does "group" mean in practice?

Option A: **One group per federation.** The federation IS the
group. All leaves are in `federation-<name>`. No sub-grouping.
Simpler, but all leaves see all memories, which is the wrong shape
for most real teams.

Option B: **Arbitrary groups inside a federation.** Leaves can be
in multiple groups. Memories are tagged with a group namespace at
write time. A leaf sees memories from all groups it's in. Matches
the PR2 set-based resolver exactly and doesn't need schema changes
beyond what PR2 already plans. More flexible but puts a policy
burden on the user (deciding what group each memory goes into).

**RESOLVED — accepted default: Option B.** It's strictly more powerful and
costs nothing over Option A. The customer starts with a single
group `customer-personal` and Lilu starts with `lilu-personal`; a
shared group `customer-and-lilu-shared` gets created when they
need cross-leaf visibility.

### Q2: Who administers the hub?

Option A: **Lilu only.** Lilu runs the hub, admits new leaves,
revokes bad ones. Customers are read-only members.

Option B: **Hub has multiple admins.** Admin role in `user_groups`,
admins can admit other leaves.

**RESOLVED — accepted default: Option A for v1.** Simpler, fewer moving
parts. Option B is a v2 thing when you have more than one
federation.

### Q3: What happens to a leaf's data when it's revoked?

Option A: **Hub deletes all memories where origin_node=<revoked
leaf>.** Clean but destroys federation history produced by that
leaf during its membership.

Option B: **Hub keeps the data, marks it read-only, blocks
further sync from that leaf.** Other group members can still see
historical memories the revoked leaf contributed.

Option C: **Hub archives the data under a separate `revoked-<node>`
namespace that no one has read access to by default.** Preserves
data for audit without leaking it.

**RESOLVED — accepted default: Option B.** Historical contribution is
valuable signal that dreams and precognitions have already learned
from; throwing it out damages the federation's cognition. The
revoked leaf is just cut off from new access, not retroactively
erased.

### Q4: Is the hub's memory ever written to by direct user action, or only via leaf sync?

Option A: **Hub is write-only via leaf sync.** No human ever calls
`nima_memorize` against the hub directly. The hub has no MCP
server, no user-facing API, only federation endpoints.

Option B: **Hub is a leaf too.** The hub node has its own
user_id, its own MCP server, and can capture memories directly.
Useful if Lilu wants her Claude Code plugin to write directly to
the hub's SQLite without an extra sync hop.

**RESOLVED — accepted default: Option B.** Lilu's homelab probably already
has Claude Code running on it; making that node also be the hub
removes a network hop for her high-volume hook-driven capture.

### Q5: How does the leaf bootstrap its group membership on first launch?

Option A: **Admin creates admission token out-of-band** (e.g. Lilu
generates a one-time token on the hub, sends it to the customer
via Signal). Customer runs provisioning script with that token.
Token is exchanged for a node_id + Ed25519 keypair + first JWT.
Token is single-use.

Option B: **Manual admission.** Admin runs a command on the hub
that adds the new node's public key (the customer emails it over)
directly. No token exchange.

**RESOLVED — accepted default: Option A.** Token exchange is a better UX
and scales to more customers.

### Q6: Does the leaf's local SQLite keep a full copy of federation memories it has read access to, or only a cache?

Option A: **Full local replica.** Every memory the leaf can read
(its own + all groups it's in) is synced to its local DB. Fast
offline recall with full federation context.

Option B: **Query cache only.** Leaf stores only its own
memories locally. Federation memories are pulled on demand at
query time and cached for ~1 hour. Smaller local DB, slower
offline behavior.

Option C: **Hybrid.** Leaf stores its own memories locally. In
addition, it opportunistically pulls high-value federation memories
(hub-produced dream insights, precognitions, user-pinned items)
into its local cache. Mid-sized, mid-complexity.

**RESOLVED — accepted default: Option C.** Option A is the best UX but
potentially huge data (the hub could have millions of rows);
Option B is the worst offline UX. Option C keeps the local DB
reasonable while still giving the user something useful when
offline.

### Q7: Should the federation sync work with different NIMA versions on different nodes?

This is a versioning question. If Lilu's laptop is on NIMA 3.2 and
the customer's Mac is still on 3.1, can they federate? Schema
drift, extraction format drift, and embedding model drift are all
potential issues.

**RESOLVED — accepted default:** all nodes in a federation must run the
same minor version (3.2.x). Hub rejects sync from leaves on a
different minor version with a clear upgrade message. Patch-level
drift is allowed.

## 12. Non-decisions / Deferred

These questions are known to exist but are deliberately not being
resolved in this RFC.

- **Encryption at rest on the hub.** Today the hub's SQLite is
  unencrypted. This is a real concern for a multi-tenant federation
  but out of scope for a hub you control personally.
- **Rate limiting on federation endpoints.** A misbehaving leaf
  could spam the hub. We'll cross that bridge when we have more
  than one customer.
- **Hub replication / HA.** The hub is a single point of failure
  in v1. Acceptable for personal federations. A multi-hub design
  with CRDT-style replication is possible but complex.
- **Public discovery / directory.** No public listing of
  federations, no discovery protocol. Admission is out-of-band.

## 13. Concrete Decisions Locked So Far

These are settled and don't need further debate:

1. **Embeddings:** ollama + nomic-embed-text 768D only. No
   alternatives. Mandatory dependency at startup.
2. **Topology:** hub-and-spoke. No leaf-to-leaf. Tailscale private
   network.
3. **Identity:** signed Ed25519 keypair per node, hub-signed JWTs
   for API auth, 5-minute TTL.
4. **Local-first writes:** the leaf's `nima_memorize` never blocks
   on the hub.
5. **Recall merge:** local + hub results merged via RRF at the
   leaf, with federation status in `search_metadata`.
6. **Hebbian graph:** node-local only. Never replicated.
7. **Dreams / precognitions / narratives:** hub-level on aggregate,
   pulled by leaves on demand.
8. **Dedup:** no cross-node dedup at the write path in v1. Read-path
   semantic near-dedup shipped as v2 in PR #272 (2026-04-14); see §8
   for the collapse rules and config knobs.
9. **MCP surface (leaf):** 4 tools per PR1 (`nima_memorize`,
   `nima_recall`, `nima_health`, `nima_forget`), no new tools
   needed for federation.
10. **Hub's role:** a NIMA with `NIMA_FEDERATION_ROLE=hub`. Same
    codebase as a leaf; different config and different
    endpoints exposed.

---

## Review checklist

Progress on converting this RFC into an implementation plan:

- [x] Q1–Q7 defaults accepted (see §11)
- [x] Phasing confirmed: PR2 parallelizes with PR4 development (not
      a strict sequence), but PR4 must not **merge** until PR2 has
      merged, since federated retrieval relies on each node's
      RRF retriever honoring the namespace filter at the SQL
      level (§10 Phase 1, revised)
- [x] Cognitive-layer rules confirmed (§7): Hebbian stays
      node-local, dreams run at both levels with provenance,
      precognitions and narratives are hub-only
- [x] v1 ships with no cross-node dedup (§8)
- [x] Embedding standardization locked: ollama + nomic-embed-text
      768D everywhere, mandatory dependency check at startup, no
      tiering on the embedding side (§4, §13 item 1)
- [ ] Customer's Mac operational prerequisites verified: Tailscale
      installed and reachable at a stable tailnet name, ollama +
      nomic-embed-text pulled locally
- [ ] RFC circulated for any second-opinion review (external
      architects, claude-code-guide, etc.) — optional, gate on
      Lilu's preference

Once the remaining two items are addressed, PR4's implementation plan gets carved
out of §10 Phase 3 and the first commits land.
