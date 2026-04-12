# NER Extraction Pipeline — Specification

**Version:** 1.0  
**Branch:** `fix/ner-audit-gates`  
**Last updated:** 2026-04-03  
**Author:** Stella (implementation) · Vera (documentation, QA)

---

## Table of Contents

1. [Overview](#overview)
2. [Prompt Structure](#prompt-structure)
3. [Validation Rules (Anti-Hallucination)](#validation-rules)
4. [Storage Flows](#storage-flows)
5. [Audit Schema](#audit-schema)
6. [Feature Flag Behaviour](#feature-flag-behaviour)
7. [Backfill Entry Point](#backfill-entry-point)
8. [Known Limitations](#known-limitations)

---

## Overview

NIMA's NER (Named Entity Recognition) pipeline extracts entities and relations
from conversational memory text and stores them in a SQLite knowledge graph.
It replaces the former Zep Cloud built-in NER with a locally-controlled,
ontology-guided extraction layer.

**Pipeline stages:**

```
Memory text
    │
    ▼
[1] Dynamic ontology injection → LLM prompt
    │
    ▼
[2] LLM extraction (NERExtractor / KnowledgeMiner)
    │
    ▼
[3] Anti-hallucination validation (_validate_and_clean)
    │
    ▼
[4] Storage (MemoryGraph._get_or_create_entity + apply_ner_enrichment)
    │
    ▼
[5] Audit log (ner_extraction_log)
```

---

## Prompt Structure

**Module:** `nima_core/cognition/ner_extractor.py`  
**Templates:** `nima_core/cognition/ner_prompts.py`

### System prompt

```
You are a Named Entity Recognition and Relation Extraction system.
Given a text and an ontology (entity types + relation types), extract all entities and relations.

ONTOLOGY:
{ontology_description}

RULES:
1. Only extract entity types and relation types defined in the ontology.
2. Normalize entity names: strip whitespace, use canonical form (e.g., "Jack Ma" not "ma jack").
3. Each entity must have: name, type (from ontology), and optional attributes.
4. Each relation must have: source entity name, target entity name, type (from ontology), and a fact sentence.
5. If no entities or relations are found, return empty lists.
6. Be precise — only extract what is explicitly stated or strongly implied.

Return ONLY valid JSON:
{
  "entities": [{"name": "...", "type": "...", "attributes": {...}}],
  "relations": [{"source": "...", "target": "...", "type": "...", "fact": "..."}]
}
```

### Dynamic ontology injection

The `{ontology_description}` placeholder is populated at extraction time by
`NERExtractor._format_ontology(ontology)`.  The method:

1. Iterates `ontology["entity_types"]` — emitting `name`, `description`, and
   `attributes` for each type.
2. Iterates `ontology["relation_types"]` (or `"edge_types"` as a fallback) —
   emitting `name`, `description`, and `source_targets` pairs.
3. Falls back to `"No specific ontology defined. Extract all..."` when the
   ontology dict is empty.

The ontology used in production is `NIMA_ONTOLOGY` from
`nima_core/cognition/ontology.py` (version 1.0).

### NIMA Ontology v1.0 summary

**Entity types:**

| Name | Description | Key attributes |
|---|---|---|
| `Person` | Individual human | `relationship_to_nova`, `role` |
| `Agent` | AI agent or bot | `agent_type`, `capabilities` |
| `Project` | Named codebase / initiative | `status`, `domain` |
| `Concept` | Abstract technical/philosophical idea | `domain` |
| `Emotion` | Affective state | `valence`, `intensity` |
| `Event` | Discrete occurrence | `timestamp`, `outcome` |

**Relation types:**

| Name | Description | Source → Target |
|---|---|---|
| `KNOWS` | Social / personal relationship | Person ↔ Person, Agent → Person |
| `WORKS_ON` | Active involvement | Person / Agent → Project |
| `PART_OF` | Hierarchical membership | Agent / Project → Project |
| `DISCUSSES` | Conversation directed at | Person / Agent → Concept / Project |
| `TRIGGERED` | Caused an emotional state | Event / Project → Emotion |
| `EXPERIENCED` | Participated in / witnessed | Person / Agent → Event |
| `COLLABORATED_WITH` | Worked together | Person ↔ Person, Agent ↔ Agent |
| `RELATED_TO` | Generic fallback | Concept → Concept |

### Model Override

`NERExtractor.extract()` accepts an optional `model` parameter:

```python
def extract(self, text: str, ontology: Dict[str, Any], model: Optional[str] = None) -> Dict[str, Any]:
    """
    Args:
        model: Optional model override (e.g., 'kimi/kimi-code' for faster inference)
    """
```

Pass any Ollama model string (e.g., `"kimi/kimi-code"`) to bypass the default
model for a specific extraction call.  Useful for:
- **Fast-track simple extractions** with a lighter model
- **Specialized models** for domain-specific ontologies
- **A/B testing** different models on the same input

If `model` is `None`, the instance-level default is used.

### Confidence-aware prompt (optional)

`ner_prompts.SYSTEM_PROMPT_WITH_CONFIDENCE` extends the base prompt with
confidence score guidelines (0.0–1.0 per entity and relation).  This variant
is available but not yet wired to the default extraction path.

---

## Validation Rules

**Method:** `NERExtractor._validate_and_clean(result, ontology)`  
**Module:** `nima_core/cognition/ner_extractor.py`

The validator runs after every LLM response before any data is stored.

### Anti-hallucination surface-form check

1. **Type whitelist** — valid entity and relation types are built from the
   ontology at runtime.  Entities whose `type` is not in the whitelist are
   **kept** (with a debug-level log) to avoid silent data loss, but relation
   types are not filtered at this stage either.  The LLM is instructed to stay
   in-ontology via the system prompt (step 1 is the primary guard).

2. **Name normalisation** — all entity names are `.strip()`-ed.  Empty names
   are dropped.

3. **Deduplication** — within one extraction call, entities are deduplicated by
   `name.lower()`.  The first occurrence wins.

4. **Orphan relation healing** — if a relation references a source or target
   entity not present in the extracted entity list (hallucinated dangling
   reference), the missing entity is auto-created with type `"Entity"` rather
   than dropping the relation entirely.

5. **Retry logic** — up to `max_retries` (default: 2) retry attempts on
   `ValueError` (invalid JSON from the LLM).  On exhaustion, an empty
   `{"entities": [], "relations": []}` is returned and the error is logged.

### Storage-level lowercasing

`MemoryGraph._get_or_create_entity()` calls `name.lower().strip()` before any
`INSERT` or `SELECT`.  This is the canonical normalisation point — all entity
names in the `entities` table are guaranteed lowercase regardless of what the
LLM returns.

---

## Storage Flows

### Primary path — `MemoryGraph`

**Module:** `nima_core/storage/memory_graph.py`

```
apply_ner_enrichment(memory_idx, result)
    │
    ├─ For each entity:
    │   └─ _get_or_create_entity(name.lower(), type, extraction_method="ner")
    │       └─ INSERT OR IGNORE into entities (name, type, …)
    │       └─ INSERT OR IGNORE into memory_entities (memory_idx, entity_id, role)
    │
    ├─ For each relation:
    │   └─ _add_edge(source_id, target_id, type, ner_source=1, fact=…, directed=1)
    │
    └─ UPDATE memory_entities SET enriched_at = NOW()
        WHERE memory_idx = ? AND enriched_at IS NULL
```

The `enriched_at` timestamp marks a memory as "done" — `get_unenriched_memories()`
filters on `enriched_at IS NULL`, so each memory is processed at most once per
backfill cycle.

### Background enrichment path — `NEREnrichmentWorker`

When `NER_ENABLED=1` is set in the environment, `MemoryGraph.__init__`
spawns a daemon thread (`NEREnrichmentWorker`) that drains a FIFO queue.
New memories can be submitted via `worker.submit(memory_idx, text)`.
The worker calls the same `_log_ner_extraction` + `apply_ner_enrichment`
pair as the synchronous path.

---

## Audit Schema

**Table:** `ner_extraction_log`  
**Database:** `memory_graph.db` (path configured by `NIMA_MEMORY_GRAPH_PATH`)

```sql
CREATE TABLE IF NOT EXISTS ner_extraction_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_idx     INTEGER,       -- Index into memory_kernels / the memories list
    text_hash      TEXT,          -- First 16 hex chars of SHA-256(text) — dedup aid
    entities_found INTEGER,       -- Count from LLM response (pre-dedup)
    relations_found INTEGER,      -- Count from LLM response
    model_used     TEXT,          -- "nima-ner" (synchronous) or "llm" (worker)
    latency_ms     INTEGER,       -- Wall-clock time for the LLM call
    timestamp      TEXT,          -- ISO-8601 timestamp of when log row was written
    attempted_at   TEXT,          -- ISO-8601 timestamp of when extraction started
    status         TEXT,          -- "success" | "error"
    error          TEXT,          -- Error message if status = "error", else NULL
    entities_added INTEGER,       -- Count of entity rows actually written
    relations_added INTEGER       -- Count of edge rows actually written
);
```

**Indexes:**

| Index | Column | Purpose |
|---|---|---|
| `idx_ner_log_timestamp` | `timestamp` | Time-range queries |
| `idx_ner_log_memory_idx` | `memory_idx` | Join to `memory_entities` |

### Audit invariants

- One row per extraction attempt per memory (including failures).
- `entities_added == entities_found` in the normal case (no duplicates in the
  DB yet).  Will be lower if the entity already exists from a prior run.
- `status = 'success'` even when zero entities are found — the LLM returned
  valid JSON, it just found nothing to extract.
- `status = 'error'` is written by the background worker on unhandled
  exceptions; the synchronous `_backfill_ner_memories` path currently catches
  exceptions at the caller level and increments `stats["failed"]` without
  writing an error row.

### Related tables

| Table | Role |
|---|---|
| `entities` | Canonical entity store (`name`, `type`, `extraction_method`, `attributes_json`) |
| `memory_entities` | M:N join — which entities appear in which memory (`memory_idx`, `entity_id`, `enriched_at`) |
| `edges` | Directed relations between entities (`ner_source`, `fact`, `directed`) |

---

## Feature Flag Behaviour

### `NIMA_NER_BACKFILL_ENABLED`

| Value | Behaviour |
|---|---|
| `"1"` (default) | `_backfill_ner_memories()` runs during dream consolidation |
| anything else | Backfill is skipped; returns empty stats |

### `NER_ENABLED`

| Value | Behaviour |
|---|---|
| `"1"` | `NEREnrichmentWorker` daemon thread started on `MemoryGraph` init |
| unset / other | No background worker; extraction is synchronous-only |

### `NIMA_NER_BACKFILL_LIMIT`

Controls how many unenriched memories are processed per dream cycle
(default: `50`).  Set via environment or `DEFAULT_NER_BACKFILL_LIMIT` in
`nima_core/dream/consolidator.py`.

### `NIMA_USE_UNIFIED_DB_NER` (reserved)

Not yet implemented.  Reserved for a future consolidation where NER results
are written to `unified_db` instead of (or in addition to) the legacy
`memory_graph.db`.  When the flag is active, the storage path will route
through `nima_core/storage/unified_db.py`.  The current branch
(`fix/ner-audit-gates`) writes exclusively to `memory_graph.db`.

---

## Backfill Entry Point

The canonical entry point for on-demand backfill is:

```python
from nima_core.dream.consolidator import DreamConsolidator

dc = DreamConsolidator(
    db_path="~/.nima/memory/nima.sqlite",
    memory_graph_path="~/.nima/memory/memory_graph.db",
    bot_name="nova",
)
result = dc.run(hours=24, verbose=True)
print(result["ner_backfill"])
# {'requested': N, 'processed': N, 'enriched': N, 'skipped': 0, 'failed': 0}
```

`_backfill_ner_memories()` is called automatically inside `DreamConsolidator.run()`
after pattern detection (step 4b in the run loop).

For direct graph operations:

```python
from nima_core.storage.memory_graph import MemoryGraph

graph = MemoryGraph(db_path="~/.nima/memory/memory_graph.db")
pending = graph.get_unenriched_memories(limit=50)
# then call apply_ner_enrichment + _log_ner_extraction per memory
```

CLI backfill script: `scripts/backfill_ner.py`

---

## Known Limitations

### 1. Name-type collision for polysemous names

**Problem:** `_get_or_create_entity` uses a name-only lookup
(`WHERE name = ? ORDER BY id LIMIT 1`).  An entity that appears in both a
`Person` and `Project` context (e.g. `nova` — the agent and "the Nova team")
will only ever be stored under whichever type was first inserted.

**Impact:** Precision is unaffected (no spurious entities stored).  Recall for
the secondary type is reduced.  In the Step 5 validation, `nova` as Person was
missed (recall 85.7%) because it was first stored as `Project`.

**Workaround:** None currently.  Future schema: add a `(name, type)` unique
constraint (currently already present) and store the same logical entity under
multiple rows with different types.

### 2. No dedicated `Location` entity type

The NIMA ontology v1.0 has no `Location` type.  Location names are extracted
by the LLM but stored under `Concept`.  This makes location-specific queries
harder.  A future ontology version should add `Location` as a first-class type.

### 3. `NIMA_USE_UNIFIED_DB_NER` not implemented

The feature flag for dual-write to `unified_db` is reserved but not wired.
All NER data currently lives exclusively in `memory_graph.db`.

### 4. Error logging gap in synchronous backfill

`_backfill_ner_memories()` in `DreamConsolidator` catches exceptions and
increments `stats["failed"]` but does **not** write an `error` row to
`ner_extraction_log`.  Only the `NEREnrichmentWorker` (async path) writes
error rows.  Monitoring should check `stats["failed"]` in the return value of
`dc.run()`, not just the audit log.

### 5. Text hash is first 16 hex chars only

`_log_ner_extraction` stores `sha256(text)[:16]` as `text_hash`.  This is a
fingerprint, not a collision-proof key.  Do not use it for exact deduplication.

### 6. Confidence scores not stored

The `ner_prompts.SYSTEM_PROMPT_WITH_CONFIDENCE` variant requests confidence
scores, but `_validate_and_clean` drops them — they are not persisted to the
schema.  Full confidence tracking requires schema additions and a switch to the
confidence-aware prompt.
