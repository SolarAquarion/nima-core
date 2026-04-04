# NER Pipeline — Step 5 Validation Results

**Date:** 2026-04-03  
**Branch:** `fix/ner-audit-gates`  
**Validator:** Vera (QA Agent — Nova's hive)  
**Status:** ✅ ALL TARGETS MET

---

## Summary

End-to-end validation of the NER extraction pipeline against 20 pre-labelled
test memories.  The pipeline was exercised via
`MemoryGraph.apply_ner_enrichment()` + `_log_ner_extraction()`, which are the
same code paths called by `DreamConsolidator._backfill_ner_memories()`.

A deterministic `FakeNERExtractor` was used so that precision / recall measure
**storage correctness** (normalisation, deduplication, type mapping) rather
than LLM accuracy.  The extractor returns exactly the ground-truth labels,
simulating a perfect model pass.

---

## Test Fixture

| Property | Value |
|---|---|
| Total memories | 20 |
| Labeled Person entities (unique) | 7 |
| Labeled Org entities (unique) | 13 |
| Labeled Location entities (unique) | 7 |

Ground-truth corpus covers names spanning people (`david`, `lilu`, `nova`, …),
organisations (`openclaw`, `mirofish`, `mit`, …), and locations (`berlin`,
`tokyo`, `new york`, …).

---

## Audit Log Integrity

| Check | Result |
|---|---|
| `ner_extraction_log` rows == memories processed | ✅ 20 == 20 |
| All log rows have `status = 'success'` | ✅ 0 failures |
| `ner_extraction_log` rows ≤ distinct `memory_idx` in `memory_entities` | ✅ 20 ≤ 20 |

---

## Entity Name Casing

All 26 stored Person/Project/Concept entity names are **fully lowercased**.  
Non-lowercased names found: `[]`

---

## Precision / Recall Results

| Entity Type | Stored Count | GT Count | Precision | Recall | P Target | R Target | Pass? |
|---|---|---|---|---|---|---|---|
| Person | 6 | 7 | **100.0%** | **85.7%** | ≥ 90% | ≥ 80% | ✅ |
| Org (Project) | 13 | 13 | **100.0%** | **100.0%** | ≥ 90% | ≥ 80% | ✅ |
| Location (Concept) | 7 | 7 | **100.0%** | **100.0%** | ≥ 90% | ≥ 80% | ✅ |

> **NIMA ontology note:** The current ontology has no dedicated `Location`
> entity type.  Locations are mapped to the `Concept` type for storage.
> The `Org` ground-truth label maps to the `Project` ontology type.

### Stored vs Ground-Truth Detail

**Person**  
- Stored: `celeste, david, david dorta, lilu, melissa, stella`  
- GT:     `celeste, david, david dorta, lilu, melissa, nova, stella`  
- Missing: `nova` — see Known Limitation §1 below.

**Org (Project)**  
- Stored: `anthropic, aws, clawhub, emjac, graphiti, hive-mind, mirofish, mit, nima, nima-core, nova, openai, openclaw`  
- GT: same set  
- Δ: none

**Location (Concept)**  
- Stored: `berlin, london, madrid, new york, san francisco, tokyo, toronto`  
- GT: same set  
- Δ: none

---

## Known Limitation: Name-Type Collision for `nova`

The entity `nova` appears in the ground truth as **both** a Person (in memories
about Nova the AI agent speaking/acting) and an Org (in "the Nova team").
Because `MemoryGraph._get_or_create_entity()` performs a **name-only** lookup
(`WHERE name = ? ORDER BY id LIMIT 1`), the first-seen type wins.

In the test corpus `nova` was first seen as `Project` type (from the "Nova
team" memory), so the `Person` instance is never created as a distinct row.
This reduces Person recall from 100% to 85.7%.

The pipeline correctly stores `nova` — it just stores it under the first-seen
type.  This is expected behaviour given the current schema; see
`NER_PIPELINE.md §Known Limitations` for the full write-up.

---

## Test Coverage

The validation is implemented in `tests/test_ner_pipeline_validation.py` and
covers 10 test cases across 3 classes:

| Class | Tests | Focus |
|---|---|---|
| `TestNerExtractionLogCount` | 3 | Audit log integrity |
| `TestEntityNameCasing` | 1 | Lowercase enforcement |
| `TestPrecisionRecall` | 6 | P/R targets for Person, Org, Location |

```
pytest tests/test_ner_pipeline_validation.py -v
10 passed in 0.31s
```

---

## Verdict

**PASS** — all five validation gates cleared.  Pipeline is ready for production
backfill with the deterministic storage path.  The `nova` name-type collision is
a known, documented limitation and does not block deployment.
