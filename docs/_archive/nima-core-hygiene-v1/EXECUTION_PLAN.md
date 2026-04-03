# Execution Plan

**Subtasks:** 6

- [0] `code` — # NER Enhancement Mission — Steps 5-6
## End-to-End Pipeline Validation & Documentation

**Status:** Ready for Execution  
**Created:** 2026-04-03  
**Duration:** 3-5 working days  
**Team:** Stella (code) + Vera (review) + Celeste (ops)

---

## Executive Summary

Complete final two steps of the NER enhancement mission for nima-core:

- **Step 5 (Validation):** Run 20 pre-labeled test memories through the full pipeline, verify ≥90% entity precision & ≥80% recall, confirm audit schema row counts match extractions, validate lowercase normalization, detect hallucinations
- **Step 6 (Documentation):** Write comprehensive NER_PIPELINE.md spec, replace inline docs with verified accurate reference documentation

**Success Criteria:**
- Entity precision ≥ 90%, recall ≥ 80% on ground-truth corpus
- Zero casing violations (Person/Org/Location must be lowercased in storage)
- Zero hallucinations (entities not appearing verbatim in source text)
- ner_extraction_log row counts match memory_kernels join
- NER_PIPELINE.md complete (deps: none)
- [1] `code` — accurate with 10+ sections

---

## Agent Assignments

| Agent | Role | Tasks | Skills |
|-------|------|-------|--------|
| **Stella ⭐** | Code Implementation | Run validation tests, fix bugs, verify storage flows | coding-agent (Claude Code), pytest, SQLite debugging |
| **Vera 🔍** | QA & Review | Audit test results, compare extracted ↔ ground truth, verify metrics | manual review, precision/recall calculation, data quality |
| **Celeste ✨** | Ops & Deployment | Monitor backfill runs, verify audit schema, document findings | ops, monitoring, database queries |
| **Luna 🌙** | Research & Docs | Research phase already complete, available for clarification | documentation, synthesis |

---

## Execution Order & Dependencies

### Phase 1: Validation Infrastructure (Days 1-2)

**Stella:** Code implementation

1. **Verify test_ner_validation.py exists (deps: 768bdf4f-86ca-4c26-aa93-d51fbd4939ec)
- [2] `code` — compiles**
   - Check: `tests/test_ner_validation.py` has 20 test cases
   - Verify: Ground-truth corpus is complete, no missing fields
   - Run: `pytest tests/test_ner_validation.py::test_ground_truth_corpus_has_20_cases -v`
   - Dependency: None

2. **Run unit tests on core components**
   - Test: KnowledgeMiner._validate_and_clean() lowercases NER types
   - Test: MemoryGraph.apply_ner_enrichment() writes audit row
   - Test: ner_extraction_log schema has all required columns
   - Commands:
     ```bash
     pytest tests/test_ner_validation.py::test_memory_graph_apply_ner_normalizes_entity_names -v
     pytest tests/test_ner_validation.py::test_memory_graph_apply_ner_enrichment_writes_ner_extraction_log -v
     pytest tests/test_ner_validation.py::test_unified_db_ner_extraction_log_schema -v
     ```
   - Dependency: Step 1

3. **Fix any schema mismatches**
   - If: Columns missing in ner_extraction_log → add via migration
   - If: Casing violations found → fix in _get_or_create_entity()
   - If: Audit rows not written → verify _log_ner_extraction() is called
   - Run tests again
   - Dependency: Step 2 (deps: e60ce511-1a9b-4a81-9268-e796d07e5e11)
- [3] `code` — ### Phase 2: End-to-End Validation (Days 2-4)

**Vera:** Review + Stella: Execution

4. **Run full 20-case ground-truth evaluation**
   - Command: `python tests/test_ner_validation.py` (standalone runner)
   - Expected output: Entity precision ≥ 90%, recall ≥ 80%
   - Time: ~2-5 minutes (real LLM calls)
   - Capture: Full output (per-case breakdown, aggregate metrics, violations)
   - Dependency: Phase 1 complete

5. **Analyze per-case results**
   - Vera: Review each case
     - Case 1-6: Basic entity extraction + relation discovery
     - Case 7-12: Complex multi-agent scenarios
     - Case 13-20: Edge cases (empty text, multiple relations, mixed types)
   - Metrics to validate:
     - True positives (entities/relations correctly extracted)
     - False positives (hallucinations, wrong types)
     - False negatives (missed entities/relations)
   - Document: Which cases failed (deps: 38d36f83-9753-48ed-95ad-659af2e03ac2)
- [3] `code` — why
   - Dependency: Step 4

6. **Verify audit schema row counts**
   - Query execution:
     ```sql
     -- Match ner_extraction_log ↔ memory_kernels
     SELECT
       COUNT(*) as total_kernels,
       SUM(CASE WHEN EXISTS (
         SELECT 1 FROM ner_extraction_log nel 
         WHERE nel.memory_id = mk.memory_id
       ) THEN 1 ELSE 0 END) as kernels_with_audit_rows
     FROM memory_kernels mk;
     
     -- Verify entity counts
     SELECT
       SUM(entities_found) as total_entities_found,
       COUNT(DISTINCT memory_id) as memories_extracted
     FROM ner_extraction_log
     WHERE status = 'success';
     ```
   - Expected: Row counts match extraction results
   - Document: Any mismatches
   - Dependency: Step 4

7. **Validate casing normalization**
   - Query:
     ```sql
     SELECT COUNT(*) as casing_violations
     FROM entities
     WHERE extraction_method = 'ner' (deps: 7be79f51-31cb-4e92-9d18-3a6f618a22d5)
- [4] `general` — type IN ('Person', 'Organization', 'Location') (deps: 8db5392c-aa17-4a81-b860-82481c855d02)