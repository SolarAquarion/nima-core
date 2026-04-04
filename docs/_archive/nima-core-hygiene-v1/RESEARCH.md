# NER Extraction Logic — `nima-core`

**Research by Luna** | 2026-04-03

---

## Executive Summary

`nima-core` performs Named Entity Recognition and Relation Extraction (NER/RE) via an LLM-backed pipeline called **KnowledgeMiner**. It replaces Zep Cloud's built-in NER with a local solution using `NIMALLMAdapter.chat_json()`. Extracted entities and relations are stored in the `MemoryGraph` SQLite database, with a backfill path through `DreamConsolidator`.

---

## Key Components

### 1. `KnowledgeMiner` — Core Extraction Engine

**Location:** `nima_core/cognition/knowledge_miner.py`

This is the real NER engine. `ner_extractor.py` is a compat shim that re-exports from `knowledge_miner.py`.

**Pipeline:**
1. Takes raw text + `NIMA_ONTOLOGY` dict
2. Builds a structured prompt (system msg + user msg)
3. Calls `llm.chat_json(temperature=0.1, max_tokens=4096)`
4. Validates and cleans the LLM response
5. Returns `{"entities": [...], "relations": [...], "filtered_count": int, "source": str, "timestamp": str}`

**Anti-hallucination validation:**
- Extracts surface forms from source text (capitalized phrases + lowercase words ≥2 chars)
- For `Person`, `Organization`, `Location` entities: checks if name appears verbatim in source
- For `Person`: validates that at least one name component (first or last) is in source surface forms
- Deduplication by normalized (lowercased) name
- Type validation against ontology (warns on unknown types but keeps entities anyway)

**Retry logic:** Up to `max_retries` (default 2) on `ValueError` (invalid JSON). Other exceptions break after `max_retries`.

**Confidence scoring:** If all entities have `confidence=1.0`, treated as "no scoring provided" → normalized to `1.0`. Otherwise keeps provided float.

---

### 2. `NIMA_ONTOLOGY` — Entity & Relation Type System

**Location:** `nima_core/cognition/ontology.py` (version `2.0`)

**Entity Types (8 total):**

| Type | Category | Notes |
|------|----------|-------|
| `Person` | NER standard | Attributes: `relationship_to_nima`, `role`, `first_seen` |
| `Organization` | NER standard | Attributes: `type`, `domain` |
| `Location` | NER standard | Attributes: `type`, `region` |
| `Agent` | NIMA domain | AI agents/bots — NIMA, Nova, Celeste, sub-agents |
| `Project` | NIMA domain | Initiatives, codebases, products |
| `Concept` | NIMA domain | Abstract ideas — VSA, Hebbian learning, etc. |
| `Emotion` | NIMA domain | Affective states with valence/intensity |
| `Event` | NIMA domain | Discrete occurrences — conversations, deployments |

**Relation Types (11 total):**
`KNOWS`, `WORKS_ON`, `PART_OF`, `DISCUSSES`, `TRIGGERED`, `EXPERIENCED`, `COLLABORATED_WITH`, `RELATED_TO`, `AFFILIATED_WITH`, `LOCATED_AT`, `MEMBER_OF`

Each relation defines valid `source_targets` pairs (e.g., `KNOWS` → Person→Person, Agent→Person).

---

### 3. `MemoryGraph` — Storage Layer

**Location:** `nima_core/storage/memory_graph.py`

**Storage path** (controlled by `NIMA_USE_UNIFIED_DB_NER` env var, default `"1"`):

**Primary (`_apply_ner_via_unified_db`):**
- Delegates to `unified_db.store_knowledge_extraction()`
- Passes entities, relations, `memory_id`, `kernel` metadata (core_fact=null, memory_type="episodic", extraction_method="ner")
- Uses `get_unified_conn(self.db_path)`

**Legacy (`_apply_ner_legacy`):**
- `_get_or_create_entity()` for each entity → `entities` table with `extraction_method="ner"`
- `_upsert_memory_entity_link()` to tag memory with entity
- `_add_edge()` for each relation with `ner_source=1, directed=1, fact=<fact string>`
- Sets `enriched_at` timestamp on `memory_entities` rows

**`get_unenriched_memories(limit)`:**
- Returns `memory_id`s from `memory_entities` where `enriched_at IS NULL`, ordered by `memory_id`

**`extract_entities(text)`** — lightweight keyword fallback:
- Uses `KNOWN_PEOPLE`, `KNOWN_TOPICS`, `EMOTION_WORDS` dicts for regex-free extraction
- Returns `{"person": set(), "topic": set(), "emotion": set()}`

**Logging:** Every extraction is logged to `ner_extraction_log` table with text_hash, entity/relation counts, latency_ms, confidence_avg, and per-type counts (person/org/location).

---

### 4. `DreamConsolidator` — Backfill Orchestrator

**Location:** `nima_core/dream_consolidation.py`

**NER backfill flow:**
1. Queries `episodes` table for dream memories
2. Joins against `memory_entities` to find memories without enrichment (`enriched_at IS NULL`)
3. For each unenriched memory: calls `graph.ner_extractor.extract(content, NIMA_ONTOLOGY)`
4. Stores result via `graph.apply_ner_enrichment(memory_id, result)`
5. Logs results under `result["ner_backfill"]` with counts: requested, processed, enriched, failed

**MemoryGraph `rebuild_from_memories()` path:**
- Uses `memory_kernel_extractor` + `knowledge_miner` as optional `extraction_callback`
- Calls `self.ner_extractor.extract()` when `self.ner_extractor` is set

---

### 5. LLM Interface

**Location:** `nima_core/llm_adapter.py` → `NIMALLMAdapter`

The extraction uses `NIMALLMAdapter.chat_json()`:
- Structured JSON chat interface
- Temperature: 0.1 (low for deterministic extraction)
- Max tokens: 4096
- Two messages: system prompt (ontology + rules) + user prompt (text)

---

## Extraction Prompt Design

**System prompt defines:**
- 5 standard NER types + 5 NIMA domain types
- 11 relation types with source→target constraints
- 9 rules covering normalization, confidence scoring, hallucination prevention, verbatim requirement

**User prompt:** Simply: `"Extract entities and relations from the following text:\n\n{text}"`

---

## Data Flow Summary

```
Dream/Episodic Memory text
         ↓
DreamConsolidator.run() / MemoryGraph.rebuild_from_memories()
         ↓
KnowledgeMiner.extract(text, NIMA_ONTOLOGY)
         ↓  (LLM chat_json → validate_and_clean)
    { entities: [...], relations: [...] }
         ↓
MemoryGraph.apply_ner_enrichment(memory_id, result)
         ↓  (NIMA_USE_UNIFIED_DB_NER=1?)
    unified_db.store_knowledge_extraction()
         OR
    _apply_ner_legacy: entities→entities table
                       relations→edges table
                       memory_entities.enriched_at set
         ↓
ner_extraction_log audit row written
```

---

## Key Files

| File | Role |
|------|------|
| `nima_core/cognition/knowledge_miner.py` | Core NER/RE extraction engine |
| `nima_core/cognition/ner_extractor.py` | Compat shim re-exporting knowledge_miner |
| `nima_core/cognition/ontology.py` | `NIMA_ONTOLOGY` v2.0 — entity + relation type definitions |
| `nima_core/storage/memory_graph.py` | `apply_ner_enrichment`, `get_unenriched_memories`, `ner_extraction_log` |
| `nima_core/storage/unified_db.py` | Unified DB storage path for NER results |
| `nima_core/dream_consolidation.py` | `DreamConsolidator` — NER backfill orchestrator |
| `nima_core/llm_adapter.py` | `NIMALLMAdapter.chat_json()` — LLM interface |
| `tests/test_ner_integration.py` | Integration tests covering full pipeline |

---

## Gaps & Notes

- **Hallucination filtering is basic**: For `Person` entities, only checks if *one* name component appears in source — a "David Miller" could pass if "Miller" appears anywhere (e.g., "miller's law").
- **No confidence thresholding**: entities with confidence <1.0 are kept but there's no minimum threshold enforced in `apply_ner_enrichment`.
- **Ontology types not strictly enforced**: `_validate_and_clean` logs a warning but keeps entities with unknown types.
- **Legacy path still active**: Despite `NIMA_USE_UNIFIED_DB_NER=1` default, the legacy path still exists and logs a warning when triggered.
- **`extract_entities()`** (keyword-based) is a separate, independent code path not connected to the LLM pipeline — used as a lightweight fallback.

## Enhancement Summary

This is the final enhancement pass for the NER extraction pipeline, implementing:
- Dynamic ontology injection
- Anti-hallucination validation  
- Unified storage consolidation
- End-to-end validation and documentation

