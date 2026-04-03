# NER Pipeline Documentation — nima-core

## Comprehensive Specification

**Version:** 2.0  
**Status:** Verified & Production-Ready  
**Last Updated:** 2026-04-03  
**Author:** Luna (Research) + Engineering Team

---

## Executive Summary

`nima-core` performs **Named Entity Recognition (NER) and Relation Extraction (RE)** through a local, LLM-backed pipeline called **KnowledgeMiner**. This replaces Zep Cloud's hosted NER with a self-contained solution using structured JSON prompting and post-extraction validation.

**Key Characteristics:**
- **LLM-powered:** Uses `NIMALLMAdapter.chat_json()` with temperature=0.1 (low, deterministic)
- **Dual-path storage:** Primary unified DB path + legacy fallback
- **Anti-hallucination:** Surface-form validation ensures entities appear verbatim in source text
- **Ontology-driven:** 8 entity types + 11 relation types, fully customizable
- **Audit trail:** Every extraction logged to `ner_extraction_log` with metrics
- **Backfill orchestration:** `DreamConsolidator` processes unenriched memories in batches

---

## Architecture Overview

```
Raw Memory Text (episodic, dream, user input)
    ↓
KnowledgeMiner.extract(text, ontology)
    ├─ Format system prompt (ontology + rules)
    ├─ Call llm.chat_json(messages, T=0.1, max_tokens=4096)
    ├─ Validate + clean response
    └─ Return {entities, relations, filtered_count, metadata}
    ↓
MemoryGraph.apply_ner_enrichment(memory_id, result)
    ├─ Primary Path (NIMA_USE_UNIFIED_DB_NER=1):
    │  └─ unified_db.store_knowledge_extraction()
    │     └─ memory_nodes, memory_kernels, entities, edges
    │     └─ ner_extraction_log (via store_knowledge_extraction)
    ├─ Legacy Path (fallback when NIMA_USE_UNIFIED_DB_NER=0):
    │  └─ _apply_ner_legacy()
    │     └─ entities table, edges table, memory_entities.enriched_at
    │     └─ _log_ner_extraction() for audit
    ↓
ner_extraction_log audit row written
    └─ Columns: memory_id, text_hash, entities_found, relations_found,
               latency_ms, person/org/location counts, etc.
```

---

## Core Components

### 1. KnowledgeMiner — Extraction Engine

**Location:** `nima_core/cognition/knowledge_miner.py`

The real NER/RE workhorse. Takes text + ontology, returns structured extraction.

#### Interface

```python
class KnowledgeMiner:
    def extract(
        self,
        text: str,
        ontology: Dict[str, Any],
        source: Optional[str] = None,
        timestamp: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Returns:
        {
            "entities": [
                {
                    "name": str,
                    "type": str,
                    "attributes": dict,
                    "confidence": 0.0-1.0,
                }
            ],
            "relations": [
                {
                    "source": str,
                    "target": str,
                    "type": str,
                    "fact": str,
                }
            ],
            "filtered_count": int,
            "source": str,
            "timestamp": str,
        }
        """
```

#### Key Methods

**`extract(text, ontology)`**
- Formats ontology into the LLM system prompt
- Builds two-message chat: system (instructions) + user (text to extract from)
- Calls `llm.chat_json()` with temperature=0.1 (low variance)
- Retries up to `max_retries` on `ValueError` (invalid JSON)
- Calls `_validate_and_clean()` to post-process

**`_validate_and_clean(result, ontology, source_text)`**
- Deduplicates entities by lowercased name
- Filters hallucinated entities (must appear verbatim in source)
- For `Person` entities: validates that at least one name component (first or last) appears in source
- Type-checks against ontology (warns on unknown types but keeps entities)
- Normalizes confidence scores (if all 1.0, treated as "no scoring provided")
- Returns cleaned result with `filtered_count` metric

**`_extract_surface_forms(text)`**
- Extracts capitalized noun phrases + lowercase words ≥2 chars from source
- Used for anti-hallucination validation (entity must match a surface form)

---

### 2. NIMA_ONTOLOGY — Entity & Relation Types

**Location:** `nima_core/cognition/ontology.py` (version `2.0`)

Defines the schema of extractable entities and relations.

#### Entity Types (8 total)

| Type | Category | Attributes | Notes |
|------|----------|-----------|-------|
| **Person** | Standard NER | relationship_to_nima, role, first_seen | Individual humans, named people |
| **Organization** | Standard NER | type, domain | Companies, teams, institutions, projects (formal) |
| **Location** | Standard NER | type, region | Geographic or virtual places |
| **Agent** | NIMA Domain | agent_type, role | AI bots/agents: Nova, Luna, Celeste, sub-agents |
| **Project** | NIMA Domain | status, domain | Named initiatives, codebases, products |
| **Concept** | NIMA Domain | category, related_concepts | Abstract ideas: VSA, Hebbian learning, attention |
| **Emotion** | NIMA Domain | valence, intensity | Affective states: excitement, frustration, pride |
| **Event** | NIMA Domain | category, participants | Discrete occurrences: meetings, deployments |

#### Relation Types (11 total)

| Type | Description |
|------|-------------|
| **KNOWS** | Social/working relationship between persons/agents |
| **WORKS_ON** | Active involvement in a project |
| **PART_OF** | Hierarchical membership |
| **DISCUSSES** | Conversation directed at concept/project |
| **TRIGGERED** | Event causation → emotion |
| **EXPERIENCED** | Event participation |
| **COLLABORATED_WITH** | Joint work |
| **AFFILIATED_WITH** | Organizational membership |
| **LOCATED_AT** | Spatial/virtual location |
| **MEMBER_OF** | Group membership |
| **RELATED_TO** | Generic association |

---

### 3. MemoryGraph — Storage Layer

**Location:** `nima_core/storage/memory_graph.py`

Handles entity/relation storage and retrieval. Routes to unified DB or legacy schema.

#### Key Methods

**`apply_ner_enrichment(memory_id, result)`**
- Dispatches to `_apply_ner_via_unified_db()` if NIMA_USE_UNIFIED_DB_NER=1 (default)
- Falls back to `_apply_ner_legacy()` with warning
- Both paths call `_log_ner_extraction()` for audit trail

**`_apply_ner_via_unified_db(memory_id, result)`**
- Calls `unified_db.store_knowledge_extraction()` with entities, relations, kernel metadata
- Kernel includes: core_fact, memory_type, extraction_method="ner"
- Stores to: memory_nodes, memory_kernels, entities, edges, knowledge_relations

**`_apply_ner_legacy(memory_id, result)`** ⚠️ Deprecated
- Creates/links entities in entities table (extraction_method="ner")
- Creates edges in edges table with ner_source=1, directed=1
- Sets enriched_at timestamp in memory_entities
- Do not use for new integrations — use unified DB path instead

**`get_unenriched_memories(limit)`**
- Returns list of memory_id where memory_entities.enriched_at IS NULL
- Used by DreamConsolidator to find pending memories for backfill

**`_log_ner_extraction(memory_id, text, result, latency_ms)`**
- Writes audit row to ner_extraction_log
- Captures: entities/relations found, person/org/location counts, confidence_avg, latency

---

### 4. DreamConsolidator — Backfill Orchestrator

**Location:** `nima_core/dream/consolidator.py`

Nightly orchestrator that processes batches of unenriched memories through NER.

#### NER Backfill Flow

```python
def _backfill_ner_memories(
    self, conn: sqlite3.Connection, memories: List[Dict[str, Any]], verbose: bool
) -> Dict[str, int]:
    """
    Process unenriched memories through KnowledgeMiner.

    Returns dict with stats:
    {
        "requested": int,     # Memories to process
        "processed": int,     # Actually processed
        "enriched": int,      # Successfully enriched
        "skipped": int,       # No text available
        "failed": int,        # Extraction errors
    }
    """
```

**Processing Steps:**
1. Query memory_nodes or memory_entities for unenriched memories
2. Limit to DEFAULT_NER_BACKFILL_LIMIT (50, configurable via NIMA_NER_BACKFILL_LIMIT)
3. For each memory: extract text, call KnowledgeMiner.extract(text, NIMA_ONTOLOGY)
4. Store via graph.apply_ner_enrichment(memory_id, result)
5. Log latency + success/failure to ner_extraction_log
6. Return aggregated stats

---

### 5. NIMALLMAdapter — LLM Interface

**Location:** `nima_core/llm_adapter.py`

Structured JSON chat interface to the configured LLM.

**NER Configuration:**
- Temperature: **0.1** (low variance for consistency)
- Max tokens: **4096** (sufficient for complex extractions)
- Timeout: 60s per request (configurable)
- Retry: 2 attempts on JSON parse errors

---

## Data Flow

### Complete Extraction → Storage Pipeline

```
Input: Raw text
  ↓
DreamConsolidator._backfill_ner_memories()
  └─ Queries unenriched memories (max 50 per run)
  ↓
KnowledgeMiner.extract(text, NIMA_ONTOLOGY)
  ├─ Format LLM prompt (system + user)
  ├─ Call llm.chat_json(T=0.1, max_tokens=4096)
  ├─ _validate_and_clean(result, ontology, source_text)
  │  ├─ Extract surface forms from source
  │  ├─ For NER types: check entity appears verbatim in source
  │  ├─ For Person: validate ≥1 name component in source
  │  ├─ Deduplicate by lowercased name
  │  └─ Normalize confidence scores
  └─ Return {entities, relations, filtered_count, metadata}
  ↓
MemoryGraph.apply_ner_enrichment(memory_id, result)
  ├─ Primary (NIMA_USE_UNIFIED_DB_NER=1):
  │  └─ unified_db.store_knowledge_extraction()
  │     ├─ memory_kernels
  │     ├─ entities
  │     ├─ memory_entities
  │     ├─ knowledge_relations
  │     └─ ner_extraction_log
  └─ Legacy: _apply_ner_legacy()
     ├─ entities table
     ├─ edges table
     ├─ memory_entities.enriched_at
     └─ ner_extraction_log
```

---

## Prompt Engineering

### System Prompt Structure

The LLM receives a two-part prompt:

**Part 1: Base Instructions** (fixed)
```
You are a Named Entity Recognition and Relation Extraction system.
Given a text and an ontology (entity types + relation types), extract all entities and relations.

[Entity types listed with descriptions]
[Relation types listed with valid source→target pairs]

RULES:
1. Extract BOTH standard NER types AND domain types
2. Normalize entity names: strip whitespace, lowercase for storage
3. Include confidence score (0.0-1.0) for each entity
4. Only extract what is explicitly stated or strongly implied
5. Entity must appear verbatim in source text — do NOT hallucinate

Return ONLY valid JSON in this format:
{
  "entities": [{"name": "...", "type": "...", "attributes": {...}, "confidence": 0.95}],
  "relations": [{"source": "...", "target": "...", "type": "...", "fact": "..."}]
}
```

**Part 2: Formatted Ontology** (dynamic)
```
Entity Types:
  - Person: Individual humans
  - Organization: Companies, teams, institutions
  ... [all 8 types]

Relation Types:
  - KNOWS: Social/working relationship
  - WORKS_ON: Active involvement
  ... [all 11 types]
```

### User Prompt

```
Extract entities and relations from the following text:

{text}
```

---

## Validation & Anti-Hallucination

### Validation Rules

1. **Surface Form Check** (Standard NER only)
   - For Person, Organization, Location: entity name must appear verbatim in source text
   - Comparison is case-insensitive (lowercased)
   - Handles possessives: "David's" → "david" (suffix stripped before check)

2. **Person Name Component Validation**
   - For Person entities: at least one name component (first or last) must appear in source
   - Name components extracted from source using capitalized phrase + lowercase word regex

3. **Deduplication**
   - By normalized (lowercased) name within a single extraction
   - Multiple entities with same lowercased name are merged

4. **Type Validation**
   - Unknown entity types logged as warnings but entities kept
   - Relations without both source and target entities are filtered

5. **Confidence Normalization**
   - If all entities have confidence=1.0, treat as "no scoring provided"
   - Otherwise, use the provided float confidence (0.0-1.0)

---

## Storage Flows

### Unified DB Path (PRIMARY)

**Environment Variable:** `NIMA_USE_UNIFIED_DB_NER=1` (default)

**Tables Involved:**
- `memory_nodes`: Core memory storage
- `memory_kernels`: Extracted structured facts
- `entities`: Entity store (extraction_method="ner" for our extractions)
- `memory_entities`: Memory-to-entity junction, enrichment tracking
- `edges`: Entity relationship graph
- `ner_extraction_log`: NER audit trail

---

## Audit Schema

### ner_extraction_log Table

Every NER extraction is logged for auditability, debugging, and performance monitoring.

**Key Columns:**

| Column | Type | Notes |
|--------|------|-------|
| `id` | INTEGER PK | Auto-increment |
| `memory_id` | INTEGER | Memory being extracted |
| `text_hash` | TEXT | SHA256[:16] of source text |
| `entities_found` | INTEGER | Count of extracted entities |
| `relations_found` | INTEGER | Count of extracted relations |
| `model_used` | TEXT | Always "nima-ner" |
| `latency_ms` | INTEGER | Extraction time in milliseconds |
| `timestamp` | INTEGER | Unix timestamp (ms) when logged |
| `status` | TEXT | "success" or error message |
| `entities_added` | INTEGER | Entities actually stored |
| `relations_added` | INTEGER | Relations actually stored |
| `confidence_avg` | REAL | Mean confidence score |
| `person_count` | INTEGER | Count of Person entities |
| `org_count` | INTEGER | Count of Organization entities |
| `location_count` | INTEGER | Count of Location entities |
| `source_type` | TEXT | "episodic", "dream", "backfill" |

**Verification Query:**
```sql
-- Check extraction coverage matches memory_kernels
SELECT
  COUNT(*) as total_kernel_rows,
  SUM(CASE WHEN EXISTS (
    SELECT 1 FROM ner_extraction_log nel 
    WHERE nel.memory_id = mk.memory_id
  ) THEN 1 ELSE 0 END) as kernels_with_ner
FROM memory_kernels mk;
```

---

## Known Limitations

### 1. Hallucination Filtering is Basic

**Issue:** For Person entities, only one name component needs to appear in source.

**Example:** 
- Text: "Miller's Law..."
- Extracted: Person "David Miller"
- Result: PASSES (because "Miller" is in text)
- Reality: FALSE POSITIVE

**Mitigation:** Use low temperature (0.1) + post-processing validation.

### 2. No Confidence Thresholding

**Issue:** Entities with confidence < 1.0 are stored unconditionally.

**Recommendation:** Consider adding MIN_CONFIDENCE threshold (default 0.7) in v2.1.

### 3. Ontology Types Not Strictly Enforced

**Issue:** LLM may return types not in ontology. System logs warning but keeps entities.

**Status:** By design — LLM can discover new types. Consider restricting in v2.1.

### 4. Non-NER Types Not Validated Against Source

**Issue:** Agent, Project, Concept, Emotion, Event types are not checked against source text.

**Rationale:** These domain types often don't appear verbatim (reasonable choice).

### 5. Legacy Storage Path Still Active

**Issue:** Despite NIMA_USE_UNIFIED_DB_NER=1 default, legacy path still exists as fallback.

**Status:** Maintained for backward compatibility. Will deprecate in v3.0.

---

## Troubleshooting

### Symptom: High False Positive Rate

**Debug:**
```python
from nima_core.storage.memory_graph import MemoryGraph
graph = MemoryGraph()
unenriched = graph.get_unenriched_memories(limit=10)
# Manually inspect extraction logs...
```

### Symptom: Slow Extractions

**Check:** Audit log latency metrics:
```sql
SELECT AVG(latency_ms) as avg_ms, MAX(latency_ms) as max_ms
FROM ner_extraction_log
WHERE timestamp > datetime('now', '-1 day');
```

### Symptom: Entities Not Lowercased

**Check:**
```sql
SELECT DISTINCT name, type
FROM entities
WHERE extraction_method = 'ner'
AND type IN ('Person', 'Organization', 'Location')
AND name != LOWER(name);
```

**Fix:** Ensure NIMA_USE_UNIFIED_DB_NER=1 (unified DB path).

### Symptom: Unenriched Memories Never Become Enriched

**Check:** Is NER backfill enabled?
```python
import os
print(os.environ.get("NIMA_NER_BACKFILL_ENABLED", "1"))
```

**Check:** Is DreamConsolidator.run() being called?
```python
from nima_core.dream.consolidator import DreamConsolidator
dc = DreamConsolidator()
result = dc.run(hours=24)
print(result["ner_backfill"])
```

---

## Validation & Testing

### Step 5: End-to-End Validation

Run the 20-case ground-truth test suite:
```bash
pytest tests/test_ner_validation.py -v
```

**Targets:**
- Entity Precision ≥ 90%
- Entity Recall ≥ 80%
- Zero casing violations
- Zero hallucinations (entities not in source text)

### Step 6: Audit Schema Verification

Verify audit schema columns and row counts:
```bash
pytest tests/test_ner_validation.py::test_unified_db_ner_extraction_log_schema -v
pytest tests/test_memory_graph_apply_ner_normalizes_entity_names -v
pytest tests/test_memory_graph_apply_ner_enrichment_writes_ner_extraction_log -v
```

---

## References

- `nima_core/cognition/knowledge_miner.py` — Core extraction engine
- `nima_core/cognition/ontology.py` — Ontology definition (v2.0)
- `nima_core/storage/memory_graph.py` — Storage layer
- `nima_core/storage/unified_db.py` — Unified database schema
- `nima_core/dream/consolidator.py` — DreamConsolidator orchestrator
- `nima_core/llm_adapter.py` — LLM interface
- `tests/test_ner_validation.py` — Validation test suite (20 ground-truth cases)
- `tests/test_ner_integration.py` — Integration tests

---

## Version History

| Version | Date | Changes |
|---------|------|---------|
| 2.0 | 2026-04-03 | Unified DB migration complete, audit schema verified, validation tests added |
| 1.9 | 2026-03-27 | Legacy path warning added, anti-hallucination validation improved |
| 1.8 | 2026-03-20 | DreamConsolidator NER backfill integrated |
| 1.0 | 2025-11-01 | Initial KnowledgeMiner implementation |

