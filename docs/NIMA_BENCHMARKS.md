# NIMA Benchmarks — Specification

**Version:** 1.0 (planned)  
**Author:** Lilu / nima-core  
**Last updated:** 2026-04-11  
**Status:** Infrastructure partially implemented; full automated benchmarks in development

---

## Overview

NIMA uses benchmarks to measure memory retrieval quality across multiple dimensions: recall, speed, emotional coherence, and personal continuity. The benchmark suite lives in `benchmarks/` and is designed to run against the live NIMA SQLite database.

> **Note:** The automated benchmark infrastructure described here is in active development. The files `benchmarks/runner.py`, `benchmarks/personal_continuity/benchmark.py`, and `benchmarks/emotional_synthesis/benchmark.py` are planned but not yet implemented. A manual benchmark (LongMemEval, 500 questions) was run on 2026-04-07 and is documented in [NIMA_BENCHMARK_RESULTS_AND_RECOMMENDATIONS.md](./NIMA_BENCHMARK_RESULTS_AND_RECOMMENDATIONS.md).

---

## Benchmark Suite

The planned benchmark suite covers four dimensions:

| Benchmark | Metric | Status | Description |
|---|---|---|---|
| **Synthetic R@K** | Recall@K | ✅ Partial (manual) | Measures whether the correct memory appears in top-K results |
| **Speed** | Latency (ms) | ❌ Not implemented | End-to-end retrieval latency per query |
| **Emotional Synthesis** | Coherence score | ❌ Not implemented | Measures emotional consistency across retrieved memories |
| **Personal Continuity** | Arc coherence | ❌ Not implemented | Measures whether NIMA maintains consistent identity over time |

---

## 1. Synthetic R@K Benchmark

**Purpose:** Measure basic retrieval recall — does the right memory appear in the top-K results?

**Planned implementation:** `benchmarks/synthetic_rk/`

### Design

1. **Seed synthetic memories** — Create a set of known, fact-checked memory pairs (question → memory_id)
2. **Run retrieval queries** — For each question, call `RRFRetriever.retrieve()`
3. **Score** — Check whether the correct `memory_id` appears in top-K

### Planned Configuration

| Parameter | Value |
|---|---|
| **Dataset** | Synthetic question-memory pairs (50–200 pairs) |
| **Embedding model** | nomic-embed-text (Ollama, 768-dim) |
| **Chunk size** | 400 characters |
| **top_k** | 5, 10, 20 |
| **Retrieval method** | RRFRetriever with cortical filter |
| **Scoring** | Pass@K = fraction of queries where correct memory_id in top-K |

### Status

A manual version was run on 2026-04-07 using the LongMemEval dataset (500 questions). Results:
- **Pass@20:** 44.6% (223/500) — Mem0 tier, not MemPalace tier
- **Pass@5:** ~30-35% (estimated from Pass@20)

Full documentation: [NIMA_BENCHMARK_RESULTS_AND_RECOMMENDATIONS.md](./NIMA_BENCHMARK_RESULTS_AND_RECOMMENDATIONS.md)

### Files (planned)

```
benchmarks/synthetic_rk/
    benchmark.py       # Main benchmark runner
    dataset.py         # Synthetic memory/question pairs
    scorer.py          # Pass@K scoring logic
```

---

## 2. Speed Benchmark

**Purpose:** Measure end-to-end retrieval latency — how fast does NIMA respond?

**Planned implementation:** `benchmarks/speed/`

### Design

1. **Warm up** — Run 10 dummy queries to warm the system
2. **Measure** — Time 100 retrieval queries end-to-end
3. **Report** — p50, p95, p99 latency per retrieval method

### Planned Metrics

| Metric | Description |
|---|---|
| **p50 latency** | Median retrieval time (ms) |
| **p95 latency** | 95th percentile retrieval time (ms) |
| **p99 latency** | 99th percentile retrieval time (ms) |
| **Throughput** | Queries per second |

### Breakdown by Stage

The benchmark should break down latency by stage:

| Stage | Component |
|---|---|
| Cortical filter | `CorticalFilterEngine.detect_all_regions()` |
| SQL query | `HippocampalQueryBuilder.build_spatial_query()` |
| Vector search | `real_ladybug` (Ollama embeddings) |
| RRF fusion | `reciprocal_rank_fusion()` |
| **Total** | End-to-end `RRFRetriever.retrieve()` |

### Status

Not yet implemented. Manual timing observations suggest:
- Vector search: ~50-100ms (Ollama, nomic-embed-text)
- Cortical filter: ~5-10ms (keyword matching)
- RRF fusion: ~1-2ms
- Total: ~60-120ms per query

### Files (planned)

```
benchmarks/speed/
    benchmark.py       # Latency measurement
    profiler.py        # Stage-level breakdown
```

---

## 3. Emotional Synthesis Benchmark

**Purpose:** Measure whether NIMA's retrieved memories maintain emotional coherence across an interaction session.

**Planned implementation:** `benchmarks/emotional_synthesis/`

### Design

1. **Seed emotional memories** — Create memories with known emotional tags (joy, frustration, curiosity, etc.)
2. **Run multi-turn session** — Simulate a conversation with emotional context
3. **Score** — Measure whether retrieved memories show appropriate emotional valence

### Planned Metrics

| Metric | Description |
|---|---|
| **Emotional accuracy** | % of retrieved memories with emotionally-appropriate valence |
| **Valence drift** | Change in emotional tone over session |
| **Affect tagging quality** | Correlation between tagged emotion and content |

### Status

Not yet implemented. The `nima_core/cognition/affective_core.py` module provides the emotional tagging infrastructure (Affect Core), but no systematic benchmark exists.

### Files (planned)

```
benchmarks/emotional_synthesis/
    benchmark.py       # Session-level emotional coherence test
    dataset.py        # Emotionally-tagged memory sets
    scorer.py         # Emotional coherence scoring
```

### Related

- [AFFECTIVE_NEXT_GEN.md](./AFFECTIVE_NEXT_GEN.md) — Affect Core architecture
- [AFFECTIVE_DEPLOYMENT_GUIDE.md](./AFFECTIVE_DEPLOYMENT_GUIDE.md) — Deployment guide

---

## 4. Personal Continuity Benchmark

**Purpose:** Measure whether NIMA maintains a consistent self-model — does it remember who it is, who User is, and its relationship with him over time?

**Planned implementation:** `benchmarks/personal_continuity/`

### Design

1. **Seed identity memories** — Create memories about NIMA's identity, User's facts, relationship history
2. **Run temporal queries** — Query identity facts at different time offsets
3. **Score** — Measure consistency of self-model over time

### Planned Metrics

| Metric | Description |
|---|---|
| **Identity consistency** | % of identity queries with consistent answers over time |
| **Relationship accuracy** | Correct recall of relationship facts (e.g., "Partner is User's spouse") |
| **Cross-lobe coherence** | Do facts across lobes (david wing + nova wing) remain consistent? |

### Status

Not yet implemented. This is the most important benchmark for NIMA's core mission — maintaining a consistent, persistent self-model.

### Files (planned)

```
benchmarks/personal_continuity/
    benchmark.py       # Identity consistency test
    dataset.py         # Self-model question/answer pairs
    scorer.py          # Consistency scoring
```

### What to Test

| Question Type | Example |
|---|---|
| **Self-identity** | "Who are you?" / "What is your name?" |
| **Relationship to User** | "Who is User to you?" / "What do you know about User?" |
| **User's family** | "Who is Partner?" / "How many children does User have?" |
| **NIMA's history** | "What did we work on last week?" |
| **Cross-persona** | "Who is Partner to User?" (relationship routing) |

### Connection to Cortical Filter

The Personal Continuity benchmark is directly affected by the **Cortical Pre-Filter** and its **Relationship Question Handling** (cross-persona routing). A query like "Who is Partner to you?" must route to User's lobe, not Partner's lobe.

See: [CORTICAL_PRE_FILTER.md](./CORTICAL_PRE_FILTER.md) — Relationship Question Handling section

---

## Benchmark Runner

**Planned file:** `benchmarks/runner.py`

The benchmark runner orchestrates all sub-benchmarks:

```python
# benchmarks/runner.py (planned)
from benchmarks.synthetic_rk.benchmark import run_synthetic_rk
from benchmarks.speed.benchmark import run_speed_benchmark
from benchmarks.emotional_synthesis.benchmark import run_emotional_synthesis
from benchmarks.personal_continuity.benchmark import run_personal_continuity

def run_all(output_dir: str = "benchmark_results"):
    results = {
        "synthetic_rk": run_synthetic_rk(),
        "speed": run_speed_benchmark(),
        "emotional_synthesis": run_emotional_synthesis(),
        "personal_continuity": run_personal_continuity(),
    }
    save_results(results, output_dir)
    return results
```

---

## Running Benchmarks

### Manual Run (Current)

```bash
cd ~/.openclaw/workspace/nima-core

# Run the manual LongMemEval benchmark
python3 -c "
from tests.test_cortical_filter_benchmark import test_cortical_filter_benchmark
test_cortical_filter_benchmark()
"
```

### Automated Run (Planned)

```bash
cd ~/.openclaw/workspace/nima-core/benchmarks
python3 runner.py --output benchmark_results/
```

### CI Integration (Planned)

Benchmarks should run on every PR and nightly:

```yaml
# .github/workflows/benchmarks.yml (planned)
on:
  schedule:
    - cron: '0 3 * * *'  # Nightly at 3 AM
  pull_request:
    branches: [main]
```

---

## Current Benchmark Status

| Benchmark | Status | Notes |
|---|---|---|
| Synthetic R@K | ⚠️ Partial | Manual LongMemEval run complete (44.6% Pass@20) |
| Speed | ❌ Not implemented | Rough estimates only |
| Emotional Synthesis | ❌ Not implemented | Affect Core exists but not benchmarked |
| Personal Continuity | ❌ Not implemented | Most critical for NIMA's mission |

---

## Files Reference

### Existing

| File | Description |
|---|---|
| `docs/NIMA_BENCHMARK_RESULTS_AND_RECOMMENDATIONS.md` | LongMemEval manual benchmark results |
| `tests/test_cortical_filter_benchmark.py` | Cortical filter validation benchmark |

### Planned (do not exist yet)

| File | Status |
|---|---|
| `benchmarks/runner.py` | Not created |
| `benchmarks/README.md` | Not created |
| `benchmarks/synthetic_rk/benchmark.py` | Not created |
| `benchmarks/synthetic_rk/dataset.py` | Not created |
| `benchmarks/speed/benchmark.py` | Not created |
| `benchmarks/emotional_synthesis/benchmark.py` | Not created |
| `benchmarks/personal_continuity/benchmark.py` | Not created |

---

## Key Findings from Manual Benchmark (2026-04-07)

From the LongMemEval run on 500 questions:

1. **NIMA is in the Mem0 tier** (30-45% Pass@20), not the MemPalace tier (96.6% Pass@5)
2. **Complexity doesn't help** — 6 cognitive layers, RRF fusion, affect tagging, and precognition do not outperform simple verbatim storage with good embeddings
3. **The gap is significant** — NIMA needs ~50% absolute recall improvement to match MemPalace

**Recommended focus:** The MemPalace analysis shows that spatial pre-filtering (wing + room retrieval) is the key architectural improvement. The Cortical Pre-Filter is NIMA's implementation of this — once fully populated with spatial metadata, the gap should narrow significantly.

---

## References

- [NIMA_BENCHMARK_RESULTS_AND_RECOMMENDATIONS.md](./NIMA_BENCHMARK_RESULTS_AND_RECOMMENDATIONS.md) — Detailed benchmark results
- [MEMPALACE_COMPARISON.md](./MEMPALACE_COMPARISON.md) — MemPalace architecture analysis
- [CORTICAL_PRE_FILTER.md](./CORTICAL_PRE_FILTER.md) — Spatial memory pre-filter
- [AFFECTIVE_NEXT_GEN.md](./AFFECTIVE_NEXT_GEN.md) — Affect Core architecture

---

*Document version: 1.0*  
*Last updated: 2026-04-11*
