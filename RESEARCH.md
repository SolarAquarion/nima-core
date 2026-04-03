# NER Extraction Logic — `nima-core`

## Overview

NIMA's Named Entity Recognition (NER) and Relation Extraction (RE) pipeline is a **pure-LLM approach** — no spaCy, no distant supervision, no rule-based extractors. Every extraction is performed by an LLM via `KnowledgeMiner`, with results stored in the knowledge graph and audited in `ner_extraction_log`.

---

## Core Components

### 1. `KnowledgeMiner` — `nima_core/cognition/knowledge_miner.py`

The main extraction engine. Receives raw text and an ontology, calls the LLM with a structured prompt, then validates and normalizes the response.

**Key methods:**
- `extract(text, ontology, source, timestamp)` → `{"entities": [...], "relations": [...]}`
- `_validate_and_clean(result, ontology, source_text)` — normalizes, deduplicates, anti-hallucinates
- `_format_ontology(ontology)` — formats ontology dict into LLM-readable text (not currently called in the extract pipeline, but available)

**Extraction prompt** (`_SYSTEM_PROMPT`):
A static system prompt instructs the LLM to extract entities and relations guided by the provided ontology. It enumerates:
- **8 entity types** across two categories
- **11 relation types** with source→target constraints
- Rules: normalize names, include confidence scores, only extract what's stated or strongly implied, no hallucination

**Temperature & token budget**: `temperature=0.1`, `max_tokens=4096` — conservative, reproducibility-leaning.

**Retry behavior**: Up to `max_retries` (default 2) on `ValueError` (invalid JSON). Returns `{"entities": [], "relations": []}` on failure.

---

### 2. `NIMA_ONTOLOGY` — `nima_core/cognition/ontology.py`

Defines the schema that guides extraction. Version `2.0`.

**Entity types (8 total):**

| Category | Type | Description |
|----------|------|-------------|
| Standard NER | `Person` | Individual humans |
| Standard NER | `Organization` | Companies, teams, open source projects |
| Standard NER | `Location` | Geographic places + virtual spaces |
| NIMA Domain | `Agent` | AI agents/bots (Nova, Celeste, sub-agents) |
| NIMA Domain | `Project` | Initiatives, codebases, products |
| NIMA Domain | `Concept` | Abstract ideas (VSA, Hebbian learning, etc.) |
| NIMA Domain | `Emotion` | Affective states |
| NIMA Domain | `Event` | Discrete occurrences (conversations, deployments) |

**Relation types (11 total):**

| Relation | Description | Valid Sources → Targets |
|----------|-------------|------------------------|
| `KNOWS` | Personal/social relationship | Person→Person, Agent→Person |
| `WORKS_ON` | Active involvement in a project | Person→Project, Agent→Project |
| `PART_OF` | Hierarchical membership | Agent→Project, Project→Project |
| `DISCUSSES` | Conversation directed at a concept/project | Person/Agent → Concept/Project |
| `TRIGGERED` | Event caused an emotional state | Event/Project → Emotion |
| `EXPERIENCED` | Person/agent participated in an event | Person/Agent → Event |
| `COLLABORATED_WITH` | Two agents/people worked together | Person→Person, Agent→Agent, Person→Agent |
| `RELATED_TO` | Generic conceptual association | Concept → Concept |
| `AFFILIATED_WITH` | Person belongs to an organization | Person → Organization |
| `LOCATED_AT` | Person/Org is in a location | Person/Organization → Location |
| `MEMBER_OF` | Person is a member of an organization | Person → Organization |

---

### 3. Anti-Hallucination Safeguards — `_validate_and_clean()`

This method is the most critical piece for quality control:

1. **Entity presence check**: For `Person`, `Organization`, `Location` types, the entity's name (with possessives stripped) must appear verbatim in the source text. If not, the entity is skipped and logged at `DEBUG` level.

2. **Deduplication**: Entities are deduplicated by normalized (lowercase) name. First occurrence wins.

3. **Unknown type handling**: If the ontology defines specific types, entities with unknown types are **kept anyway** (warn-but-keep, not hard reject). This prevents losing entities when the LLM invents intermediate types.

4. **Relation auto-completion**: If a relation references an entity the LLM didn't separately list, that entity is auto-added with type `Entity` and empty attributes.

5. **Confidence normalization**: If all confidence scores are `1.0`, they're treated as "no scoring provided" and reset to `1.0`. Otherwise, individual scores are preserved.

6. **Fallback fact sentence**: If a relation has no `fact` field, a synthetic one is generated: `"{source} {relation_type} {target}"`.

---

### 4. Storage Pipeline

**Old path** (legacy `MemoryGraph`): `memory_graph.py`
- `apply_ner_enrichment(memory_id, result)` — stores entities and relations, marks `memory_entities.enriched_at`
- `get_unenriched_memories(limit)` — returns memory IDs where `enriched_at IS NULL`
- Stores to `entities` table with `extraction_method = "ner"`
- Creates edges in `edges` table with `ner_source = 1`
- **Audit**: `ner_extraction_log` table records every extraction attempt (entities_found, relations_found, latency_ms, status, error)

**New path** (unified DB — `unified_db.py`):
- `store_knowledge_extraction(conn, memory_id, kernel, entities, relations, extraction_latency_ms)` — writes to:
  - `memory_kernels` — core_fact, memory_type, entities_json, relations_json, extraction_latency_ms
  - `entities` — upserted by name+type
  - `memory_entities` — junction table linking memory to entity
  - `knowledge_relations` — typed edges with source/target
  - `ner_extraction_log` — full audit trail including person/org/location counts

---

### 5. Backfill Flow — `DreamConsolidator._backfill_ner_memories()`

Called during dream consolidation (`consolidator.py`):

1. Checks `NIMA_NER_BACKFILL_ENABLED` env var (default `1`)
2. Queries for **pending memories** — either:
   - `memory_nodes` that have no corresponding `memory_kernels` entry, OR
   - `memory_entities` rows where `enriched_at IS NULL`
3. Batches up to `DEFAULT_NER_BACKFILL_LIMIT` (env `NIMA_NER_BACKFILL_LIMIT`, default 50)
4. For each memory: calls `KnowledgeMiner.extract(text, NIMA_ONTOLOGY)`
5. Stores results via `store_knowledge_extraction()`
6. Logs stats: `requested`, `processed`, `enriched`, `skipped`, `failed`

**Lazy initialization**: `KnowledgeMiner` and `NIMALLMAdapter` are imported and instantiated on first use (inside the method) to avoid circular import issues.

---

## Data Model Summary

```
memory_nodes
  └── memory_kernels (NER-extracted core facts, entities, relations)
  └── memory_entities (junction: memory → entity)
  └── ner_extraction_log (audit: success/fail, counts, latency)

entities
  └── name (lowercased, normalized)
  └── type (Person, Agent, Project, etc.)
  └── extraction_method ("ner" or "keyword")
  └── attributes_json
  └── mention_count, first_seen, last_seen

edges
  └── source_id, target_id
  └── relationship (KNOWS, WORKS_ON, etc.)
  └── ner_source = 1
  └── fact (the source sentence)
  └── directed = 1
```

---

## Key Design Decisions

1. **LLM-only**: No spaCy or CRF layer. The quality is entirely prompt + model dependent. The `temperature=0.1` guardrail reduces variability but doesn't eliminate hallucination.

2. **Name normalization**: All entity names are lowercased on storage. The LLM is asked to preserve original casing for display, but the graph stores `name.lower()`.

3. **Ontology as guide, not gate**: The ontology guides the LLM but isn't a hard schema enforcer. Unknown entity/relation types are allowed through.

4. **Separate standard vs. domain types**: The ontology explicitly distinguishes standard NER types (Person, Org, Location) from NIMA domain types (Agent, Project, Concept, Emotion, Event). This enables cross-linking episodic memories to general knowledge.

5. **No batch extraction**: `KnowledgeMiner.extract()` processes one text chunk at a time. The backfill loop handles batching externally.

6. **Dual storage paths**: Legacy `MemoryGraph` and new `unified_db` both implement NER storage. The `ner_extractor.py` shim exists for backwards compatibility, redirecting to `knowledge_miner.py`.

---

## Gaps & Notes

- The `_format_ontology()` method in `KnowledgeMiner` is defined but **never called** in the current `extract()` flow — the system prompt is static and doesn't inject the actual ontology at runtime. This means the LLM is working from the hardcoded prompt rather than the dynamic ontology passed in.
- `source` and `timestamp` parameters to `extract()` are reserved for future use but currently discarded (`del` statement).
- The `ner_extraction_log` table tracks per-extraction metrics but the `Confidence_avg`, `person_count`, `org_count`, `location_count` columns in the unified DB schema are populated but the actual population logic wasn't traced in this pass.
- There is **no spaCy dependency** in the codebase for NER. The Zep-style NER is fully replaced.
