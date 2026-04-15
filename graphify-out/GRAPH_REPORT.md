# Graphify Report: nima-core

## Corpus Stats
- Total files: 247 (203 code)
- Words: ~296,810
- AST nodes: 3,873
- AST edges: 9,479

## Knowledge Graph
- Nodes: 3825
- Edges: 7447
- Communities: 122

## Top God Nodes (most connected)
- **rrf_retriever_rrfretriever** (RRFRetriever) — 136 edges
- **sparse_block_vsa_sparseblockhdvector** (SparseBlockHDVector) — 100 edges
- **memory_graph_memorygraph** (MemoryGraph) — 88 edges
- **uncertainty_scorer_uncertaintyscorer** (UncertaintyScorer) — 82 edges
- **init_rationale_1** (V2 Miners - Algorithmic pattern extraction from memory data.) — 81 edges
- **precognition_nimaprecognition** (NimaPrecognition) — 74 edges
- **darwinism_darwinianengine** (DarwinianEngine) — 71 edges
- **ner_extractor_nerextractor** (NERExtractor) — 71 edges
- **circuit_breaker_circuitbreaker** (CircuitBreaker) — 67 edges
- **context_generator_contextgenerator** (ContextGenerator) — 66 edges

## Surprising Connections
- `LabeledMemory` ↔ `MemoryGraph` — inferred connection - not explicitly stated in source; bridges separate communities; peripheral node `LabeledMemory` unexpectedly reaches hub `MemoryGraph`
- `Step 5 — End-to-end NER pipeline validation.  Runs ``DreamConsolidator._backfill` ↔ `MemoryGraph` — inferred connection - not explicitly stated in source; bridges separate communities; peripheral node `Step 5 — End-to-end NER pipeline validation.  Runs ``DreamConsolidator._backfill` unexpectedly reaches hub `MemoryGraph`
- `Deterministic extractor that returns the ground-truth labels for each     memory` ↔ `MemoryGraph` — inferred connection - not explicitly stated in source; bridges separate communities; peripheral node `Deterministic extractor that returns the ground-truth labels for each     memory` unexpectedly reaches hub `MemoryGraph`
- `Return {gt_type: [(text, name), …]} for all 20 memories.` ↔ `MemoryGraph` — inferred connection - not explicitly stated in source; bridges separate communities; peripheral node `Return {gt_type: [(text, name), …]} for all 20 memories.` unexpectedly reaches hub `MemoryGraph`
- `Compute precision and recall from flat lists of lowercased names.` ↔ `MemoryGraph` — inferred connection - not explicitly stated in source; bridges separate communities; peripheral node `Compute precision and recall from flat lists of lowercased names.` unexpectedly reaches hub `MemoryGraph`
