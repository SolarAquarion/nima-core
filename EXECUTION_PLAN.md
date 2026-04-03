# Execution Plan

**Subtasks:** 5

- [0] `code` — # MISSION.md — Robust NER Extraction for nima-core Episodic Memory

**Project:** nima-core Episodic Memory NER Pipeline  
**Mission ID:** `be92a3df-6814-42d5-aca6-8e7e383fed0f`  
**Phase:** 2 of NER Extraction Implementation  
**Date:** 2026-04-03

---

## 1. Executive Summary

The nima-core episodic memory system has a pure-LLM Named Entity Recognition pipeline via `KnowledgeMiner`, but three critical gaps undermine its reliability:

1. **Static system prompt bypasses the dynamic ontology** — `_format_ontology()` is defined but never called; the LLM works from hardcoded text rather than the actual `NIMA_ONTOLOGY` schema
2. **Standard NER types (Person, Organization, Location) are under-enforced** — the anti-hallucination check validates name presence but doesn't cross-reference against a surface-form dictionary or casing authority
3. **Dual storage paths create divergence risk** — legacy `MemoryGraph` (deps: none)
- [1] `code` — new `unified_db` both write NER results; they can diverge on entity counts, relation types, (deps: 7635a95b-0e28-4544-8449-57e3a283322e)
- [2] `code` — audit completeness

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
- **Action:** In `extract()`, call `self._format_ontology(ontology)` (deps: 13f0dea5-14ab-4ed5-afe6-0fb9119fd04e)
- [3] `general` — inject its output into the LLM prompt (replace or augment the static `_SYSTEM_PROMPT` text)
- **Action:** Stop discarding `source` (deps: 3be2a155-9e6f-4d5f-ad93-7c98294d0cdf)
- [4] `code` — `timestamp` params — pass `source` into the extraction context so provenance is preserved
- **Verification:** Unit test that the same ontology passed to `extract()` is reflected in the LLM prompt sent
- **Depends on:** None
- **Risk level:** Medium — changes prompt behavior; start with a marginal improvement (append formatted ontology), don't replace the static prompt wholesale

### Step 2 — Strengthen anti-hallucination for Person/Org/Location *(Stella)*
- **File:** `nima_core/cognition/knowledge_miner.py` (`_validate_and_clean`)
- **Action:** Add a surface-form extraction pre-pass: run a simple regex/token pass over `source_text` to build a set of capitalized noun phrases, then only allow Person/Org/Location entities whose canonical name appears in that set
- **Action:** For Person entities, validate that at least one name component (first or last) appears in source text
- **Action:** Log every entity that fails the presence check at `INFO` level (not just DEBUG), (deps: 8b1e6fe0-2fbb-4866-b1d4-1b6657c58a5e)