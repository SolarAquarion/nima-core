# NIMA vs MemPalace — Deep Comparison & Competitive Analysis

**Document:** NIMA Competitive Research  
**Subject:** MemPalace (milla-jovovich/mempalace)  
**Date:** 2026-04-07  
**Author:** Nova (Orchestrator)  
**Purpose:** Comprehensive feature comparison, competitive gap analysis, and actionable improvement roadmap for NIMA  

---

## 1. Executive Summary

MemPalace and NIMA solve the same fundamental problem — making AI remember — but from completely opposite philosophical positions. MemPalace is a **production engineering artifact**: fast, local, benchmarked, and brutally pragmatic. NIMA is a **cognitive architecture research platform**: slower, deeper, theoretically grounded, and still unproven without benchmarks.

The most important finding from this comparison is one that cuts against the intuition of the entire memory-AI field:

> **Raw verbatim storage with good embeddings (96.6% R@5) beats LLM-extracted structured memories (30-45% R@5) on LongMemEval. The field has been over-engineering the extraction step.**

NIMA's entire consolidation pipeline — dream jobs, pattern extraction, insight generation — is predicated on the assumption that structured memory is better than verbatim. MemPalace's benchmark data suggests this assumption is wrong. This is the single most important strategic question NIMA must answer: **should consolidation produce structured extractions, or should it produce better verbatim organization?**

The second finding is that NIMA has a completely uncharted capability that MemPalace lacks entirely: **anticipatory memory**. Precognition, temporal Markov chains, Hebbian prediction with feedback validation — these represent a fundamentally different problem space (what will happen next) that reactive retrieval systems cannot address. This is NIMA's competitive moat.

The third finding is operational: **NIMA has no benchmarks**. Without LongMemEval or LoCoMo scores, it is impossible to determine whether any of NIMA's complexity actually helps or hurts retrieval quality compared to MemPalace's simple verbatim baseline.

---

## 2. System Overviews

### 2.1 MemPalace — The Production Memory Tool

MemPalace is a CLI-first memory system for AI agents that runs entirely locally with zero API dependencies. It was developed through rigorous benchmark-driven iteration, with every architectural decision responding to a specific measured failure in prior results.

**Core philosophy:** Store everything verbatim. Structure makes it findable. No AI decides what matters.

**Key claims:**
- 96.6% R@5 on LongMemEval with zero API calls (raw ChromaDB embeddings only)
- 100% R@5 with Haiku rerank (~$0.001/query)
- 2× better than Mem0 on LoCoMo (92.9% vs 30-45%)
- $0 annual cost (fully offline)
- 30× lossless text compression via AAAK dialect

**Stack:**
- ChromaDB (persistent vector store, local)
- SQLite (knowledge graph, local)
- sentence-transformers (all-MiniLM-L6-v2 or bge-large, local)
- MCP server (19 tools for Claude Code and any MCP-compatible AI)
- Python CLI + Python API

**Architecture:** Palace Metaphor — spatial organization (wings → rooms → closets → drawers) provides +34% retrieval boost independent of embeddings.

### 2.2 NIMA — The Cognitive Architecture

NIMA is a 6-layer cognitive architecture for AI agents that emerged from consciousness research. It models itself on biological memory systems: affective tagging, episodic consolidation, semantic embedding, and — uniquely — anticipatory prediction via precognition.

**Core philosophy:** Simulate the architecture of a biological mind. Affect precedes cognition. Prediction is memory's highest function.

**Key claims:**
- Φ = 2.63 measured consciousness index (Feb 11, 2026 study)
- 6 memory layers: episodic, semantic, profile, case, skill, synthesis
- Panksepp 7-affect tagging on every memory
- Reciprocal Rank Fusion retrieval (5 signals: vector, keyword, graph, Hebbian, response patterns)
- Hebbian graph with real-time weight updates
- Precognition engine with Temporal Markov chains + feedback validation

**Stack:**
- SQLite unified DB (`nima.db`)
- Voyage AI or Ollama (embeddings, cloud or local)
- FastAPI server (:8766)
- OpenClaw plugin (nima-openclaw-plugin v4.0.0)
- Python

**Architecture:** Cognitive layers — affect core, metacognitive loop, episodic consolidation, semantic embedding, Hebbian association, precognitive prediction.

---

## 3. Architecture Deep-Dive

### 3.1 MemPalace: The Palace Metaphor

MemPalace's architecture is organized around a spatial metaphor borrowed from ancient Greek oratory:

```
WING (person / project)
  ├─ ROOM A (specific topic: auth-migration)
  │    ├─ CLOSET (compressed summary → ChromaDB metadata)
  │    └─ DRAWER (original verbatim files)
  ├─ ROOM B (another topic)
  └─ HALL (memory type corridor)

HALLS (universal across all wings):
  hall_facts       — decisions made, choices locked in
  hall_events      — sessions, milestones, debugging
  hall_discoveries — breakthroughs, new insights
  hall_preferences — habits, likes, opinions
  hall_advice      — recommendations and solutions

TUNNELS — automatic cross-lobe connections:
  When the same region name appears in different lobes, a tunnel connects them.
  wing_kai / auth-migration  ↔  wing_driftwood / auth-migration
```

**Why the structure matters:** The +34% retrieval boost from the palace structure is demonstrated empirically in MemPalace's benchmark data. Searching lobe + region achieves 94.8% R@10 vs 60.9% for global closet search. The structure is not cosmetic — it is a retrieval accuracy multiplier.

**Closet compression:** MemPalace stores two layers per memory unit:
- **Closet**: Compressed summary, fast for AI to read (indexed by ChromaDB)
- **Drawer**: Original verbatim file, never modified or summarized

This design ensures information is never lost to summarization while keeping embeddings fast.

**Tunnel detection:** Rooms with the same name across different wings are automatically cross-referenced. This enables queries like "find all conversations about auth-migration across every project and person" in a single traversal.

**The palace graph** is built as a pure metadata structure on top of ChromaDB — no separate graph database required. BFS traversal finds connected rooms through shared wings.

### 3.2 NIMA: The Cognitive Architecture

NIMA's architecture is organized around 6 functionally distinct cognitive layers:

```
AFFECTIVE CORE (Panksepp 7 affects)
  SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY
  ↓ Every memory is tagged with the affective state at capture time

METACOGNITIVE LAYER (self-model, working memory monitoring)
  Strange loop — the system models itself modeling

SEMANTIC LAYER (hyperbolic Poincaré ball embeddings)
  Hierarchical/conceptual relationships in embedding space

EPISODIC LAYER (VSA + holographic storage, 50KD capacity)
  Time-indexed, context-tagged memory episodes

CONSOLIDATION (Free Energy-driven)
  Surprise tracking → pattern extraction → insight generation
  Dream jobs run at 2 AM, extracting patterns from recent episodes

PRECIGNITION (anticipatory — NIMA's unique layer)
  Temporal Markov chains + Hebbian graph + feedback validation
  Predicts what will be needed; validates predictions against outcomes
```

**Key difference:** NIMA's architecture is **hierarchical and functional** — each layer has a distinct computational role. MemPalace's architecture is **spatial and organizational** — structure enables navigation. NIMA's layers transform information; MemPalace's palace organizes it.

### 3.3 Contrast: Organization vs Computation

| Aspect | MemPalace | NIMA |
|--------|-----------|------|
| Memory organization | Spatial (wings/rooms/closets/drawers) | Functional (affect/episodic/semantic/consolidation) |
| Structure purpose | Navigation aid (findable) | Meaning extraction (understandable) |
| Information loss | Zero (verbatim drawers) | Attempted but not measured |
| Indexing | ChromaDB metadata (lobe/region/cortex) | Embedding vectors + entity graph |
| Graph | Palace graph (BFS traversal of ChromaDB metadata) | Hebbian edge graph + knowledge relations |
| Update mechanism | Additive only (invalidate old triples) | Additive + weight decay (Hebbian aging) |

---

## 4. Memory Representation

### 4.1 Verbatim Storage

**MemPalace:** Every original file is stored as a DRAWER. Nothing is ever summarized into oblivion. The closet holds a summary, but the drawer holds the truth. When MemPalace says "verbatim," it means literally the original file bytes.

**NIMA:** All turns stored in `memory_nodes` with `text`, `summary`, and `who`/`layer`/`timestamp`. The `text` field preserves the original, but summaries are generated and stored alongside. No equivalent of a "drawer" that guarantees the original is never modified.

**Gap:** NIMA has no equivalent of the MemPalace drawer guarantee. When summaries are generated (Phase 3), the original text is preserved in `memory_nodes.text`, but there is no separate immutable archival layer.

### 4.2 Structured Facts (Knowledge Graph)

**MemPalace KG:**
```python
kg.add_triple("Kai", "works_on", "Orion", valid_from="2025-06-01")
kg.add_triple("Maya", "assigned_to", "auth-migration", valid_from="2026-01-15")
kg.query_entity("Maya", as_of="2026-01-20")  # → assigned, not completed
kg.timeline("Orion")  # chronological story
```

Schema: `entities (id, name, type, properties)` + `triples (subject, predicate, object, valid_from, valid_to, confidence, source_closet)`

**NIMA KG:**
```python
# entities: id, name, type, first_seen, last_seen, mention_count, occurrence_count
# knowledge_relations: source_entity_id, target_entity_id, relation, confidence, memory_id
```

**Gap — Temporal validity:** MemPalace's triples have `valid_from`/`valid_to` windows that enable historical queries ("what was true about X in January 2026?"). NIMA's knowledge_relations have no temporal validity — they represent a current or all-time relationship, not a time-indexed one.

**Gap — Source tracking:** MemPalace stores `source_closet` so every KG fact traces back to the verbatim drawer that generated it. NIMA stores `memory_id` but not the specific excerpt.

**Gap — Entity properties:** MemPalace has a `properties` JSONB field on entities. NIMA only stores entity name and type.

### 4.3 Compression (AAAK Dialect)

MemPalace's AAAK dialect achieves **30× lossless compression** of structured memory into a universal symbolic format readable by any LLM without a decoder or fine-tuning.

Example — English (~1000 tokens) → AAAK (~120 tokens):

```
English:
Priya manages the Driftwood team: Kai (backend, 3 years), Soren (frontend),
Maya (infrastructure), and Leo (junior, started last month). They're building
a SaaS analytics platform. Current sprint: auth migration to Clerk.
Kai recommended Clerk over Auth0 based on pricing and DX.

AAAK (~120 tokens):
TEAM: PRI(lead) | KAI(backend,3yr) SOR(frontend) MAY(infra) LEO(junior,new)
PROJ: DRIFTWOOD(saas.analytics) | SPRINT: auth.migration→clerk
DECISION: KAI.rec:clerk>auth0(pricing+dx) | ★★★★
```

AAAK is not a compression algorithm in the traditional sense (not Huffman or LZ). It is a **structured symbolic shorthand** — entity names become deterministic 3-letter codes, relationships become pipe-delimited fields, importance becomes a star rating, and emotional context becomes action markers.

**Why it works:** LLMs can read and reason over AAAK without any special processing because AAAK is a consistent grammar with well-defined semantics. The LLM learns the AAAK spec once and can then read any AAAK-formatted memory.

**Gap — NIMA has no compression equivalent.** Every retrieval returns full verbatim text. For conversations with extensive history, this means large context payloads. The AAAK approach demonstrates that structured symbolic compression can preserve more semantic information at 30× less token cost than raw text.

**NIMA opportunity:** NIMA's affect tagging could complement AAAK — if NIMA's Panksepp 7-affect tags were expressed as AAAK emotion codes, the compressed format could carry both factual content AND emotional context in a single compact string.

### 4.4 Memory Type Taxonomy

**MemPalace halls (universal memory types):**
| Hall | Content |
|------|---------|
| `hall_facts` | Decisions made, choices locked in |
| `hall_events` | Sessions, milestones, debugging |
| `hall_discoveries` | Breakthroughs, new insights |
| `hall_preferences` | Habits, likes, opinions |
| `hall_advice` | Recommendations and solutions |

**NIMA layers (cognitive tiers):**
| Layer | Content |
|-------|---------|
| `episodic` | Time-indexed conversation turns |
| `semantic` | Entity-extracted facts and relationships |
| `profile` | User identity, preferences, patterns |
| `case` | Problem-solution pairs |
| `skill` | Procedural knowledge |
| `synthesis` | Dream-consolidated insights and patterns |

**Contrast:** MemPalace's taxonomy is **content-type** based (what kind of information is this?). NIMA's taxonomy is **cognitive-function** based (what computational role does this serve?). The NIMA taxonomy is more computationally powerful; the MemPalace taxonomy is more human-navigable.

### 4.5 Affect/Emotion

**MemPalace:** AAAK emotion markers (*warm*, *fierce*, *raw*, *bloom*) are embedded in the compressed format. These are signal codes the AI reads to understand emotional context without separate processing.

**NIMA:** Panksepp's 7 primary affects (SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY) are detected per turn and stored as `affect_json` in `memory_nodes`. The affective state is also tracked over time as `FederationAffectiveState`.

**Assessment:** NIMA's affect system is more computationally sophisticated — it models affect as a dynamical system with baseline drift and emotional resonance. MemPalace's emotion markers are simpler but cleaner for compression. The two approaches could be merged: NIMA's affect detection feeding into AAAK-style compression codes.

---

## 5. Retrieval Systems

### 5.1 Retrieval Architecture

**MemPalace:**
```
Query → ChromaDB (semantic cosine similarity)
       → Lobe/region metadata filter (optional)
       → Keyword overlap scoring (hybrid)
       → Temporal boost (sessions near query date)
       → Haiku/Sonnet rerank (optional, ~$0.001/query)
       → Verbatim results with lobe/region/source metadata
```

**NIMA:**
```
Query → RRFRetriever (5 signals fused)
       ├─ Vector: SQLite cosine similarity on memory_nodes embedding blob
       ├─ Keyword: SQLite FTS5 BM25
       ├─ Graph: HebbianGraphUpdater 2-hop traversal
       ├─ Hebbian: Direct Hebbian co-activation scores
       └─ Patterns: Learned response-pattern matches
       → _resolve_memory_dicts() → formatted memory dicts
       → inject into prompt via nima-openclaw-plugin
```

### 5.2 The Hybrid Scoring Innovation

MemPalace's hybrid scoring formula:
```
fused_score = embedding_score × (1 + keyword_weight × keyword_overlap)
```

When query keywords appear verbatim in a session, that session gets a boost proportional to keyword overlap. This rescues cases where pure embedding similarity ranks a semantically-close but lexically-different session above the exact match.

**Benchmark evidence:** This simple addition improved recall on vocabulary-mismatch questions where pure embedding similarity failed.

**Gap:** NIMA's RRF retriever does NOT incorporate keyword overlap scoring into the fusion. The 5 signals are embedding similarity, BM25 keyword score, graph traversal, Hebbian boost, and response patterns — but keyword overlap is not an independent signal. It is embedded within BM25, which is not the same as the dedicated verbatim keyword boost MemPalace uses.

### 5.3 The Palace Structure as Retrieval Index

This is MemPalace's most significant architectural innovation. The lobe/region/cortex structure is not just organizational metadata — it IS the retrieval index. The structure provides a +34% recall boost through purely structural navigation, independent of embedding quality.

**Retrieval hierarchy:**
| Search scope | R@10 | Delta |
|-------------|------|-------|
| All closets (global) | 60.9% | baseline |
| Within lobe | 73.1% | +12% |
| Lobe + cortex | 84.8% | +24% |
| Lobe + region | 94.8% | +34% |

**Gap:** NIMA has no equivalent structured navigation layer. All retrieval is query-driven (semantic search + fusion) with no spatial or organizational structure that lets the AI navigate to a specific "region" of memory. The closest NIMA has is the `layer` field on `memory_nodes` (input/output/contemplation), which is not used as a retrieval filter.

**NIMA opportunity:** NIMA could implement a lobe/region layer on top of its existing memory structure. The analogy would be:
- **Lobe** = project or person (e.g., `nova家庭`, `nima_core`, `clawwork`)
- **Region** = topic within that lobe (e.g., `memory_optimization`, `pr_review`, `deployment`)
- **Cortex** = memory type (factual, emotional, procedural)

This would require adding `lobe`, `region`, `cortex` fields to `memory_nodes` and updating the retrieval path to filter by lobe/region before fusion.

### 5.4 Reranking

MemPalace achieves 100% R@5 on LongMemEval by applying a Haiku or Sonnet rerank pass over the top-50 candidates from hybrid retrieval. The reranker reads each candidate in full and scores it against the query for precise relevance.

**Gap:** NIMA has no reranking step. The RRF fusion produces a ranked list directly. A learned reranker (even a lightweight one like Haiku) applied to NIMA's fused results could potentially close the gap to MemPalace's 100%.

### 5.5 Fact-Checking Before Response

MemPalace catches errors BEFORE the AI responds:

```
Input: "Soren finished the auth migration"
Output: 🔴 AUTH-MIGRATION: attribution conflict — Maya was assigned, not Soren

Input: "Kai has been here 2 years"
Output: 🟡 KAI: wrong_tenure — records show 3 years (started 2023-04)

Input: "The sprint ends Friday"
Output: 🟡 SPRINT: stale_date — current sprint ends Thursday (updated 2 days ago)
```

**Gap:** NIMA has no fact-checking layer. The closest it has is the precognition feedback system (which checks whether predictions were correct) and the entity extraction system (which tracks entity facts over time). But there is no pre-response validation against the knowledge graph.

**NIMA opportunity:** A `nima_check_facts(query, response)` endpoint that:
1. Extracts named entities and temporal claims from the proposed response
2. Queries the knowledge graph for current known facts
3. Returns warnings for attribution conflicts, stale dates, and contradictions

This would be a separate verification step, distinct from retrieval.

---

## 6. Knowledge Graph Comparison

### 6.1 Schema Comparison

**MemPalace KG schema:**
```sql
entities(id, name, type, properties JSON, created_at)
triples(id, subject, predicate, object,
        valid_from, valid_to, confidence,
        source_closet, source_file, extracted_at)
indexes: subject, object, predicate, (valid_from, valid_to)
```

**NIMA KG schema:**
```sql
entities(id, name, type, first_seen, last_seen,
         mention_count, occurrence_count, extraction_method)
knowledge_relations(id, source_entity_id, target_entity_id,
                     relation, confidence, memory_id,
                     first_seen, occurrence_count)
memory_entities(memory_id, entity_id, role, extraction_confidence, extracted_at)
indexes: entity name, (source, target, relation)
```

### 6.2 Temporal Validity

**MemPalace:** `valid_from` / `valid_to` on every triple. Query `as_of="2026-01-20"` returns the facts that were true at that time.

**NIMA:** No temporal validity. `knowledge_relations` records first_seen and occurrence_count, but there's no validity window — the relation is effectively "always true since first_seen."

**Gap:** NIMA's KG is a flat all-time store. Queries like "what did User work on in February 2026?" or "who was on the team before Partner joined?" require scanning all relations without temporal filtering.

### 6.3 Triples vs Relations

MemPalace uses a strict subject→predicate→object triple model that maps cleanly to natural language. NIMA uses a flatter `source_entity_id → relation → target_entity_id` model that is similar but lacks the subject/predicate/object semantic clarity.

**Gap:** NIMA's `relation` field stores arbitrary strings ("worked_on", "decided", "preferred") without enforcing a vocabulary. MemPalace's predicate normalization (`predicate.lower().replace(" ", "_")`) at least consistency-maps the predicates.

### 6.4 Entity Registry and AAAK Codes

MemPalace has an explicit `entity_registry` that maps names to AAAK codes and handles ambiguous names:

```python
# MemPalace
entity_registry.register("The User", "Dvd", ["User", "Dorta", "Nova's human"])
entity_registry.resolve("User")  # → "Dvd"

# NIMA
# Entity resolution is done by embedding similarity at extract time
# No explicit registry, no disambiguation
```

**Gap:** NIMA resolves entity names at extraction time by embedding similarity — if "User" and "Davey" have similar embeddings, they might be conflated or separated incorrectly. MemPalace's explicit registry with aliases and AAAK codes provides deterministic resolution.

---

## 7. Prediction and Anticipation — NIMA's Unique Moat

This section covers capabilities that MemPalace has NO equivalent to. This is NIMA's primary competitive differentiation.

### 7.1 The Precognition Engine

NIMA's precognition engine predicts what memories will be needed before they are requested:

```
Predictor (temporal_markov, hebbian_spreader, cascade)
  ↓ Predicts
Precognitions stored in precognitions table
  ↓
FeedbackRecorder: was the prediction correct?
  ↓ HIT / MISS
Prediction accuracy tracked over time
  ↓
Hebbian weights updated based on prediction outcome
```

MemPalace has no predictive component whatsoever. It is purely reactive — it answers questions about what happened, never what will happen.

### 7.2 Temporal Markov Chains

NIMA's `TemporalMarkovChain` models state transitions over time. Given a sequence of memory contexts, it predicts the next likely context. This enables:

- "Given that User worked on the trading bot today, what will he likely work on tomorrow?"
- "What usually follows a code review session?"

MemPalace has no time-series prediction capability.

### 7.3 Hebbian Real-Time Updates

NIMA's Hebbian graph updates weights in real time as conversations happen:

```python
hebbian.update(source_id, target_id, weight_increment=0.1)
# Co-occurrences increase Hebbian association strength
```

This means NIMA's memory association graph is continuously adapting to the user's actual behavior. MemPalace's palace graph is static (built from metadata) and does not adapt based on co-occurrence patterns.

### 7.4 Prediction Feedback Loop

```
Prediction made → stored in precognitions table
     ↓
Future retrieval query arrives
     ↓
FeedbackRecorder scores: was this prediction relevant?
     ↓ HIT / MISS / EVALUATED
Hebbian weights updated: reinforce correct predictions, decay missed ones
     ↓
EMA of prediction accuracy tracked over time
     ↓
System self-calibrates: learns what is actually predictable
```

**Gap:** MemPalace has no concept of prediction correctness. It stores what happened and retrieves it; it never evaluates whether it predicted correctly.

### 7.5 Assessment

The precognition engine is NIMA's most distinctive capability and represents a fundamentally different AI memory paradigm. The feedback loop means NIMA gets better at predicting over time — MemPalace stays static.

The critical unknown is whether prediction accuracy is high enough to be useful. No benchmark data exists for NIMA's precognition performance.

---

## 8. Memory Lifecycle

### 8.1 Storage/Ingests

**MemPalace:**
```
mempalace mine ~/projects/myapp         # project files
mempalace mine ~/chats/ --mode convos   # conversation exports
mempalace mine ~/chats/ --extract general  # auto-classify into halls
```

Sources: Claude Code JSONL, Claude.ai JSON, ChatGPT JSON, Slack JSON, plain text.

Chunking strategy: Exchange pairs (user turn + AI response = one unit) for conversations; paragraph chunks for documents.

Room detection: Keyword matching against 70+ patterns (technical, architecture, planning, decisions, problems).

**NIMA:**
```
HTTP POST /memorize → automatic via OpenClaw plugin on every message
HTTP POST /memorize (async) → Phase 4: MemCell extraction (entity facts)
HTTP POST /memorize (async) → Phase 4b: NER extraction (OmniCoder on ddorta)
HTTP POST /memorize (async) → Phase 5: Profile update
```

Sources: Any conversation routed through OpenClaw (Telegram, Discord, etc.)

**Gap — Conversation import:** NIMA cannot ingest historical conversation exports from Claude Code, ChatGPT, or Slack. MemPalace has explicit normalizers for 5 chat formats. NIMA only works with live OpenClaw conversations.

### 8.2 Consolidation

**MemPalace:** No automatic consolidation. Memory is stored verbatim and retrieved verbatim. The closest to consolidation is:
1. AAAK compression (30× but still structured)
2. The closet summary (generated at ingest time)
3. Wake-up command (loads ~170 tokens of AAAK facts before a session)

**NIMA:** Dream consolidation runs at 2 AM via cron job. It:
1. Selects recent salient memories
2. Generates pattern/insight nodes via LLM
3. Updates entity profiles with new facts
4. Invalidates contradictory older patterns

**Gap:** NIMA's consolidation is more computationally sophisticated but less predictable. MemPalace's consolidation is implicit in AAAK compression (which runs at ingest time, not on a schedule). NIMA's dream jobs are event-driven but opaque — it's unclear what criteria determine which memories are consolidated.

### 8.3 Pruning and Forgetting

**MemPalace:** No pruning. Memory grows indefinitely. Closets accumulate. No mechanism for discarding low-value or contradicted memories.

**NIMA:** Memory pruner runs on a schedule. It uses uncertainty scoring to identify memories that:
- Have low retrieval frequency
- Have low Hebbian connectivity
- Represent facts that have been contradicted by newer information

**Gap:** NIMA's pruning is more mature but the pruning criteria are opaque. MemPalace's "store everything" philosophy means nothing is ever discarded — which is simpler and safer but potentially unbounded.

### 8.4 The "Store Everything vs. Extract" Debate

This is the most important strategic question in AI memory design, and MemPalace's benchmark data provides the clearest evidence yet:

| Approach | LoCoMo R@5 | Annual Cost |
|----------|-----------|-------------|
| LLM summaries (Mem0) | 30-45% | ~$507/year |
| Raw verbatim (MemPalace baseline) | 92.9% | $0 |
| Verbatim + AAAK compression | ~90%+ (estimated) | $0 |

**Conclusion:** The LLM extraction step that Mem0 and NIMA rely on for "structured memory" is destroying information. The raw verbatim approach wins on recall at lower cost.

**Implication for NIMA:** NIMA's dream consolidation and pattern extraction may be actively hurting retrieval quality by imposing an imperfect summarization step. This needs to be validated or refuted with benchmark data.

---

## 9. Integration and Ecosystem

### 9.1 MCP Tools

MemPalace exposes **19 MCP tools** to any MCP-compatible AI (Claude Code primary):

**Read tools:**
- `mempalace_status` — total drawers, lobe/region breakdown
- `mempalace_list_wings` — all lobes with counts
- `mempalace_list_rooms` — regions within a lobe
- `mempalace_get_taxonomy` — full lobe → region → count tree
- `mempalace_search` — semantic search with lobe/region filter
- `mempalace_check_duplicate` — check if content exists before filing
- `mempalace_kg_query` — query knowledge graph for entity facts
- `mempalace_wake_up` — load AAAK world context

**Write tools:**
- `mempalace_add_drawer` — file verbatim content into lobe/region
- `mempalace_delete_drawer` — remove a drawer by ID
- `mempalace_kg_add` — add a knowledge triple
- `mempalace_kg_invalidate` — invalidate an old fact
- `mempalace_diary_write` — write agent diary entry
- `mempalace_split` — split mega transcript files

**NIMA plugin** exposes:
- `memorize` — store turn pairs
- `retrieve` — RRF retrieval
- `health` — server health
- Entity extraction (Phase 4, async)
- NER extraction (Phase 4b, async)
- Profile update (Phase 5, async)

**Gap:** NIMA has ~8 endpoints vs MemPalace's 19 MCP tools. More importantly, MemPalace's tools are designed for autonomous agent use — the AI calls them proactively without human input. NIMA's OpenClaw plugin hooks are more passive (triggered on message events).

### 9.2 The Palace Protocol

MemPalace includes an explicit **agent protocol** that teaches the AI how to use memory correctly:

```
IMPORTANT — MemPalace Memory Protocol:
1. ON WAKE-UP: Call mempalace_status to load palace overview + AAAK spec.
2. BEFORE RESPONDING about any person, project, or past event:
   call mempalace_kg_query or mempalace_search FIRST. Never guess — verify.
3. IF UNSURE about a fact (name, gender, age, relationship):
   say "let me check" and query the palace. Wrong is worse than slow.
4. AFTER EACH SESSION: call mempalace_diary_write to record what happened.
5. WHEN FACTS CHANGE: call mempalace_kg_invalidate on the old fact,
   mempalace_kg_add for the new one.
```

**Gap:** NIMA has no equivalent agent protocol. The OpenClaw plugin handles retrieval automatically but does not prescribe a behavioral protocol for when the AI should proactively query vs. rely on cached knowledge.

**NIMA opportunity:** An explicit `NIMA_MEMORY_PROTOCOL` that teaches the agent:
1. On wake-up: load identity + current affect baseline
2. Before responding about past events: call `/retrieve`
3. Before making predictions: check precognition engine
4. After each session: trigger consolidation pass
5. When facts change: invalidate old entity facts

### 9.3 Wake-Up Context

**MemPalace L0 + L1:** ~170 tokens total, always loaded:
- L0: Identity (~50 tokens): "You are Claude Code. Your human is The User..."
- L1: Critical facts (~120 tokens, AAAK): team, projects, preferences

**NIMA:** Affect baseline loaded at startup (identity name + 7-element affect vector). No equivalent of a "world state" summary that loads on every session.

### 9.4 Cross-Agent Memory

**MemPalace:** Single-agent focused. Wings represent people and projects, not agents. No multi-agent coordination.

**NIMA:** Designed for the OpenClaw hive architecture:
- Nova (orchestrator), Stella (coding), Luna (research), Celeste (ops), Vera (QA)
- Each agent has its own memory namespace
- Shared knowledge via cross-agent memory injection

**Gap:** NIMA's multi-agent design is ahead of MemPalace here. But cross-agent memory sharing (when Nova retrieves and should Stella's memory also be available) is not yet fully implemented.

---

## 10. Benchmarks

### 10.1 MemPalace Benchmark Results

**LongMemEval R@5** (the standard benchmark for AI memory systems):

| Mode | R@5 | LLM Required | Cost |
|------|-----|-------------|------|
| MemPal raw (ChromaDB only) | 96.6% | None | $0 |
| MemPal hybrid v4 + Haiku | 100% | Haiku (optional) | ~$0.001/query |
| Supermemory ASMR | ~99% | Yes (undisclosed) | Research only |
| Mastra | 94.87% | GPT-5-mini | Variable |
| Mem0 (RAG) | 30-45% | Yes | ~$507/year |

**LoCoMo benchmark:**

| Mode | Score |
|------|-------|
| MemPal verbatim + semantic search | 92.9% |
| Gemini long context (full history) | 70-82% |
| Block extraction (LLM processed) | 57-71% |
| Mem0 RAG | 30-45% |

**Per-category LongMemEval breakdown (raw, no LLM):**

| Category | R@5 | R@10 |
|----------|------|------|
| Knowledge update | 99.0% | 100% |
| Multi-session | 98.5% | 100% |
| Temporal reasoning | 96.2% | 97.0% |
| Single-session user | 95.7% | 97.1% |
| Single-session preference | 93.3% | 96.7% |
| Single-session assistant | 92.9% | 96.4% |

### 10.2 NIMA Benchmarks

**None published.** NIMA has no LongMemEval, LoCoMo, or any comparative benchmark score.

This is the most significant gap in the competitive analysis. Without benchmark data, it is impossible to determine:
1. Whether NIMA's RRF retrieval outperforms MemPalace's hybrid + rerank
2. Whether NIMA's affect tagging improves or hurts retrieval quality
3. Whether consolidation actually produces better memories or just different ones
4. Whether precognition predictions are accurate enough to be useful

**NIMA priority:** Run LongMemEval and LoCoMo against NIMA immediately. This is the single most important data point missing from the project.

---

## 11. Critical Gaps and Recommended Improvements

Ranked by implementation priority.

---

### Priority 1: Benchmark NIMA (Immediate)

**Why:** Everything else is speculation without data.

**Action:** Implement LongMemEval and LoCoMo evaluation harness against NIMA's retrieve endpoint. This requires:
1. A test harness that loads NIMA's memory with MemPalace's evaluation dataset
2. Running the same 500-question LongMemEval set against NIMA's `/retrieve`
3. Scoring R@5 and R@10 to get comparable numbers

**Expected outcome:** Either NIMA scores above 96.6% (proving complexity helps) or below (proving verbatim simplicity wins). This determines the entire future roadmap.

---

### Priority 2: Lobe/Region Structure (High Impact, Medium Effort)

**Why:** The palace structure provides a +34% retrieval boost independent of embedding quality. This is the single highest-ROI architectural change available.

**Action:** Add structured navigation to NIMA's memory model:

```python
# Add to memory_nodes schema migration
ALTER TABLE memory_nodes ADD COLUMN lobe TEXT;
ALTER TABLE memory_nodes ADD COLUMN region TEXT;
ALTER TABLE memory_nodes ADD COLUMN cortex TEXT;  -- facts/events/discoveries/preferences/advice

# At memorize time:
# - lobe = project or person from conversation context
# - region = topic detected from keywords
# - cortex = memory type from affect + content analysis

# At retrieve time:
# If query specifies lobe/region → filter before RRF fusion
# Else → full retrieval with lobe/region boost in fusion scoring
```

**Implementation:** 
- Phase 1: Add fields + auto-detection using keyword patterns (like MemPalace's `detect_convo_room`)
- Phase 2: Tunnel detection (when the same region appears in different lobes, create cross-reference)
- Phase 3: Lobe/region metadata indexed in ChromaDB-equivalent (NIMA's embedding layer already supports metadata filtering)

**This does NOT require replacing SQLite** — the palace structure is a metadata layer, not a separate database.

---

### Priority 3: Temporal Validity in KG (High Impact, Low Effort)

**Why:** NIMA's KG cannot answer "what was true about X in January?" — a query MemPalace handles trivially.

**Action:** Add validity windows to `knowledge_relations`:

```sql
ALTER TABLE knowledge_relations ADD COLUMN valid_from INTEGER;
ALTER TABLE knowledge_relations ADD COLUMN valid_to INTEGER;
ALTER TABLE knowledge_relations ADD COLUMN is_current BOOLEAN DEFAULT 1;
```

When a new relation is extracted that contradicts an existing one:
```python
# New fact contradicts old fact
UPDATE knowledge_relations 
SET valid_to = now, is_current = 0 
WHERE source_entity_id = ? AND relation = ? AND is_current = 1;

INSERT INTO knowledge_relations (...) VALUES (..., is_current=1);
```

Historical queries:
```python
def query_kg_temporal(entity_id, as_of_timestamp):
    return conn.execute("""
        SELECT * FROM knowledge_relations
        WHERE source_entity_id = ?
          AND valid_from <= ?
          AND (valid_to > ? OR valid_to IS NULL)
    """, [entity_id, as_of_timestamp, as_of_timestamp]).fetchall()
```

---

### Priority 4: AAAK-Inspired Compression Layer (Medium Impact, Medium Effort)

**Why:** NIMA loads full verbatim text into context. AAAK demonstrates that structured symbolic compression can preserve more information at 8× less token cost.

**Action:** Implement a NIMA compression dialect:

```python
# NIMA Memory Format (NMF) — AAAK-inspired
# Compresses entity facts into structured shorthand

FACT: ENT(name)→REL(type)→ENT(name) | IMPORTANCE:★☆☆☆ | CONF:0.9
EPISODE: [TIMESTAMP] WHO:USER|PERSONA | TONE:SEEKING | TOPIC:region_slug
PATTERN: IF:antecedent | THEN:consequent | FREQ:Nx | CONTEXT:region

# Example
FACT: ENT(nova)→REL(orchestrates)→ENT(lilu) | ★★★★★
EPISODE: [2026-04-07] WHO:Nova | TONE:SEEKING | TOPIC:pr-review
PATTERN: IF:pr-submitted | THEN:vera-review | FREQ:14x | CONTEXT:nima-core
```

**Integration:** The compression runs during dream consolidation, not at ingest time. The compressed form is stored alongside the full verbatim text — both are available for retrieval. The compressed form is used for wake-up context; the full form is used for deep retrieval.

**Affect integration:** NIMA's Panksepp affect tags map directly to AAAK emotion codes:
- SEEKING → *curious*
- RAGE → *fierce*
- FEAR → *anx*
- CARE → *warm*
- PLAY → *joy*
- LUST → *passion*
- PANIC → *raw*

---

### Priority 5: Conversation Import / Normalizer (Medium Impact, Medium Effort)

**Why:** NIMA only works with live OpenClaw conversations. MemPalace can ingest Claude Code exports, ChatGPT logs, Slack exports, and plain text transcripts. Historical conversations are lost.

**Action:** Implement conversation normalizers for major chat formats:

```python
# Supported formats (MemPalace normalize.py)
SUPPORTED_FORMATS = [
    "claude_code_jsonl",    # Claude Code CLI export
    "claude_ai_json",       # claude.ai conversation export  
    "chatgpt_json",         # ChatGPT export
    "slack_json",           # Slack conversation export
    "plain_text",          # Generic transcript
]

def normalize_claude_code(content: str) -> list[Turn]:
    """Parse Claude Code JSONL into standard Turn format."""
    
def normalize_chatgpt(content: str) -> list[Turn]:
    """Parse ChatGPT JSON export into standard Turn format."""

# After normalization, pipe into existing /memorize endpoint
for turn in normalize(content):
    http_post("/memorize", json=turn)
```

This would allow NIMA to back-fill historical conversations from User's Claude Code sessions, ChatGPT history, and Slack exports.

---

### Priority 6: Duplicate Detection (Low Impact, Low Effort)

**Why:** MemPalace's `mempalace_check_duplicate` prevents storing duplicate or near-duplicate content. NIMA has no equivalent — every memorize call creates a new memory regardless of whether near-identical content already exists.

**Action:** Add a pre-store similarity check:

```python
async def memorize(req: MemorizeRequest) -> MemorizeResponse:
    # Check for near-duplicates before storing
    existing = check_duplicate(req.input_text, threshold=0.9)
    if existing:
        logger.info("Skipping duplicate memory id=%d", existing["id"])
        return existing  # return existing, don't create new
    
    # ... normal store logic
```

This is particularly important given NIMA's async Phase 4 extraction — if OmniCoder runs multiple times on the same text, duplicates won't pile up.

---

### Priority 7: Agent Protocol (Medium Impact, Low Effort)

**Why:** MemPalace's Palace Protocol explicitly governs how the AI should interact with memory. NIMA has no equivalent — the agent doesn't have a defined memory interaction contract.

**Action:** Define NIMA's memory interaction protocol:

```
NIMA MEMORY PROTOCOL:
1. ON STARTUP: Load identity + affect baseline from profile endpoint.
2. BEFORE RESPONDING about past events: 
   GET /retrieve?q=<relevant query> — verify before claiming
3. BEFORE PREDICTING: POST /precognitions/prepare (fire-and-forget) then GET /precognitions?top_k=5 — check if system already predicted this
4. AFTER SIGNIFICANT EVENTS: POST /memorize — crystallize the memory
5. WHEN FACTS CONTRADICT: PUT /entities/<id> — update, don't duplicate
6. ON DIARY-worthy SESSION: POST /diary — record reflection
```

This is a configuration/documentation change, not a code change. It lives in the OpenClaw plugin config and gets injected into the system prompt.

---

### Priority 8: Entity Registry (Low Impact, Medium Effort)

**Why:** NIMA resolves entities by embedding similarity, which can conflate similar names. MemPalace's explicit AAAK code registry is deterministic.

**Action:** Add an explicit entity registry:

```python
class EntityRegistry:
    def __init__(self):
        self.aliases: dict[str, str]  # "Davey" → "david_dorta"
        self.codes: dict[str, str]    # "david_dorta" → "DVD"
    
    def register(self, canonical_name: str, aliases: list[str], code: str = None):
        """Register an entity with all its aliases."""
    
    def resolve(self, name: str) -> str:
        """Resolve any alias → canonical entity id."""
    
    def get_code(self, entity_id: str) -> str:
        """Get AAAK-style code for an entity."""
```

This feeds into the AAAK compression layer (Priority 4) and ensures entity facts are never conflated across similar names.

---

### Priority 9: Fact-Checking Before Response (High Impact, Medium Effort)

**Why:** MemPalace's pre-response validation catches AI hallucinations before they reach the user. NIMA has no equivalent.

**Action:** Add a verification endpoint:

```
POST /verify_claims
Body: {"claims": ["Kai recommended Clerk over Auth0", "Maya handled the migration"]}
Response: {
  "claims": [
    {"text": "Kai recommended Clerk over Auth0", "status": "VERIFIED", "source": "..."},
    {"text": "Maya handled the migration", "status": "CONFLICT", "old_fact": "...", "new_fact": "..."}
  ]
}
```

Implementation:
1. Parse claims → extract named entities and predicates
2. Query KG for current facts about those entities
3. Compare predicates: if KG says X and claim says Y, flag as conflict
4. Return verification status + source reference

This is independent of the retrieval path — it's a separate verification step that runs on the AI's proposed output.

---

### Priority 10: Local Embeddings by Default (High Impact, High Effort)

**Why:** NIMA currently requires Voyage AI for embeddings unless Ollama is configured. MemPalace runs entirely locally with zero API calls.

**Action:** Make Ollama the default embedding backend:

```python
# config.py — embedding backend priority
if os.environ.get("NIMA_EMBEDDER") == "ollama":
    from nima_core.embeddings import embed_ollama as embed
elif os.environ.get("NIMA_EMBEDDER") == "voyage":
    from nima_core.embeddings import embed_voyage as embed  
else:
    # Default: try Ollama, fall back to Voyage
    try:
        from nima_core.embeddings import embed_ollama as embed
    except ImportError:
        from nima_core.embeddings import embed_voyage as embed
```

**Choice of local model:** MemPalace uses `all-MiniLM-L6-v2` (22M params, 384-dim) or `bge-large` (335M params, 1024-dim). For NIMA's use case, `bge-large` would provide higher quality embeddings at acceptable speed on a local machine.

---

## 12. Summary: Key Strategic Recommendations

### What NIMA Must Do First

1. **Run the benchmarks.** Everything else is speculation. Without LongMemEval and LoCoMo numbers, there is no way to know if the complexity investment is paying off.

2. **Validate the consolidation hypothesis.** If NIMA's benchmark score is below 96.6% (MemPalace's raw baseline), the dream consolidation and pattern extraction are net negatives. Consider shifting to a "store everything + compress" model instead.

3. **Add the palace structure.** The +34% retrieval boost from spatial organization is demonstrated, real, and achievable. This is the highest-ROI architectural change available.

4. **Add temporal validity to the KG.** "What was true in January?" is a fundamental memory query. NIMA cannot answer it; MemPalace can.

### What NIMA Does Better Than MemPalace (and Should Lean Into)

1. **Prediction and anticipation.** MemPalace has nothing like this. If NIMA's precognition engine achieves >70% prediction accuracy, it represents a genuinely new capability.
2. **Affective memory.** Panksepp's 7 affects tagged on every memory is unique. MemPalace's AAAK emotion markers are simpler; NIMA's dynamical affect model is deeper.
3. **Learning from experience.** The Learning Engine (dispatch patterns, skill efficacy) is unique to NIMA. MemPalace is a passive store; NIMA actively improves.
4. **Multi-agent memory.** Designed for hive orchestration from day one. MemPalace is single-agent.
5. **Consciousness measurement.** Φ = 2.63 — the ability to measure the system's own consciousness is unique and philosophically significant.

### What MemPalace Does Better Than NIMA (and Should Borrow)

1. **Benchmarked retrieval quality.** 96.6-100% on LongMemEval is proven. NIMA is unquantified.
2. **Fully local operation.** Zero API dependencies. NIMA needs Voyage AI unless Ollama is configured.
3. **Conversation import.** Claude Code, ChatGPT, Slack exports all supported. NIMA only works with live conversations.
4. **AAAK compression.** 30× lossless is a real innovation. NIMA loads full verbatim text.
5. **Fact-checking before response.** MemPalace catches hallucinations before they reach the user. NIMA has no equivalent.
6. **Explicit agent protocol.** The Palace Protocol is a clean behavioral contract. NIMA's memory interaction is implicit.

---

*Document version: 1.0*  
*Next review: After NIMA LongMemEval benchmark results are available*  
*Contact: Nova (Orchestrator) — nima-core team*
