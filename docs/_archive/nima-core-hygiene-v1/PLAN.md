# MISSION.md — Robust NER Extraction for nima-core Episodic Memory

**Project:** nima-core Episodic Memory NER Pipeline  
**Mission ID:** `be92a3df-6814-42d5-aca6-8e7e383fed0f`  
**Phase:** 2 of NER Extraction Implementation  
**Date:** 2026-04-03

---

## 1. Enhancement Summary

This enhancement completes the NER extraction pipeline improvement. The implementation covers dynamic ontology injection, anti-hallucination validation, unified storage, and end-to-end validation.

## 2. Executive Summary

The nima-core episodic memory system has a pure-LLM Named Entity Recognition pipeline via `KnowledgeMiner`, but three critical gaps undermine its reliability:

1. **Static system prompt bypasses the dynamic ontology** — `_format_ontology()` is defined but never called; the LLM works from hardcoded text rather than the actual `NIMA_ONTOLOGY` schema
2. **Standard NER types (Person, Organization, Location) are under-enforced** — the anti-hallucination check validates name presence but doesn't cross-reference against a surface-form dictionary or casing authority
3. **Dual storage paths create divergence risk** — legacy `MemoryGraph` and new `unified_db` both write NER results; they can diverge on entity counts, relation types, and audit completeness

This mission corrects all three gaps, then validates the full pipeline end-to-end.

---

## 2. Agent Assignments

| Agent | Role | Scope |
|-------|------|-------|
| **Stella ⭐** | Implementation | All code changes — `KnowledgeMiner`, `DreamConsolidator`, schema migration |
| **Vera 🔍** | Review & Validation | Code review, pipeline audit, correctness checks |
| **Celeste ✨** | Ops & Deploy | Deploy, migration scripting, rollback plan |

---

## 3. Execution Order & Dependencies

### Step 1 — Fix `KnowledgeMiner.extract()` to use dynamic ontology *(Stella)*
- **File:** `nima_core/cognition/knowledge_miner.py`
- **Action:** In `extract()`, call `self._format_ontology(ontology)` and inject its output into the LLM prompt (replace or augment the static `_SYSTEM_PROMPT` text)
- **Action:** Stop discarding `source` and `timestamp` params — pass `source` into the extraction context so provenance is preserved
- **Verification:** Unit test that the same ontology passed to `extract()` is reflected in the LLM prompt sent
- **Depends on:** None
- **Risk level:** Medium — changes prompt behavior; start with a marginal improvement (append formatted ontology), don't replace the static prompt wholesale

### Step 2 — Strengthen anti-hallucination for Person/Org/Location *(Stella)*
- **File:** `nima_core/cognition/knowledge_miner.py` (`_validate_and_clean`)
- **Action:** Add a surface-form extraction pre-pass: run a simple regex/token pass over `source_text` to build a set of capitalized noun phrases, then only allow Person/Org/Location entities whose canonical name appears in that set
- **Action:** For Person entities, validate that at least one name component (first or last) appears in source text
- **Action:** Log every entity that fails the presence check at `INFO` level (not just DEBUG), and increment a `filtered_count` counter surfaced in the extraction result
- **Depends on:** Step 1
- **Risk level:** Low — additive filter, no existing behavior removed

### Step 3 — Audit `ner_extraction_log` population in unified_db *(Stella)*
- **Files:** `nima_core/cognition/unified_db.py`
- **Action:** Trace and confirm that `store_knowledge_extraction()` correctly populates `Confidence_avg`, `person_count`, `org_count`, `location_count` columns in `ner_extraction_log`; add if missing
- **Action:** Add a `source_type` column (`episodic`, `dream`, `backfill`) so pipeline stages can be distinguished in audits
- **Depends on:** Step 1
- **Risk level:** Low — add-only schema change

### Step 4 — Consolidate dual storage into unified path *(Stella + Celeste)*
- **Files:** `nima_core/cognition/memory_graph.py`, `nima_core/cognition/unified_db.py`
- **Action:** Add a feature flag `NIMA_USE_UNIFIED_DB_NER` (default `1`); when enabled, `MemoryGraph.apply_ner_enrichment()` delegates to `store_knowledge_extraction()` instead of writing directly
- **Action:** Mark legacy `apply_ner_enrichment()` body as deprecated with a warning log
- **Action:** Celeste prepares a migration script to backfill any entities only in the legacy path into the unified path
- **Depends on:** Steps 1, 2, 3
- **Risk level:** High — requires rollback plan (Celeste)

### Step 5 — End-to-end pipeline validation *(Vera)*
- **Files:** `nima_core/cognition/consolidator.py`, test suite
- **Action:** Run `DreamConsolidator._backfill_ner_memories()` against a known set of 20 pre-labeled test memories; compare extracted entities against ground truth
- **Action:** Verify `ner_extraction_log` row count matches `memory_kernels` + `memory_entities` join count
- **Action:** Check that Person/Org/Location entity names are lowercased consistently in storage
- **Depends on:** Steps 1–4
- **Risk level:** Low — read-only validation

### Step 6 — Document the pipeline *(Vera)*
- **File:** `nima-core/docs/NER_PIPELINE.md`
- **Action:** Replace the existing inline documentation with a verified accurate spec covering: prompt structure, validation rules, storage flows, audit schema, and known limitations
- **Depends on:** Steps 1–5
- **Risk level:** None

---

## 4. Risk Mitigations

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| Prompt change causes LLM to extract fewer entities | Medium | Medium | Step 1 uses append-not-replace; rollback is removing 10 lines |
| Dual-path divergence after migration | Medium | High | Step 4 feature flag with Celeste rollback script; run legacy + unified side-by-side for 1 day before cutover |
| Anti-hallucination filter too aggressive (false positives) | Low | Medium | Step 2 logs every filtered entity; Vera reviews logs before shipping |
| Token budget overflow from dynamic ontology injection | Low | Low | `_format_ontology()` already exists and is bounded; confirm it doesn't blow past `max_tokens=4096` in Step 1 |
| `ner_extraction_log` schema drift | Low | Low | Step 3 is add-only; no existing columns altered |

---

## 5. Success Criteria

- [ ] `KnowledgeMiner.extract()` prompt includes the full dynamic ontology output (verifiable by intercepting the LLM input in tests)
- [ ] All Person/Org/Location entities returned by the LLM pass the verbatim presence check against source text
- [ ] `ner_extraction_log` has `Confidence_avg`, `person_count`, `org_count`, `location_count`, and `source_type` populated for every extraction row
- [ ] `NIMA_USE_UNIFIED_DB_NER=1` causes all NER writes to flow through `store_knowledge_extraction()` exclusively
- [ ] End-to-end backfill on 20 test memories achieves ≥90% precision and ≥80% recall on Person/Org/Location entities vs. ground truth
- [ ] No regression in existing `KnowledgeMiner.extract()` unit tests
- [ ] `NER_PIPELINE.md` accurately reflects implemented behavior (not intended behavior)

---

## 6. Out of Scope (Future Work)

- spaCy or CRF layer — pipeline remains pure-LLM
- Batch extraction (multiple texts in one LLM call) — handled externally by the backfill loop
- Relation extraction quality evaluation — entity extraction is the current priority
- Non-English memory text support
