# SOMNI-NIMA: Uncertainty-Gated Dream Consolidation for nima-core

## Design Document v1.0

> Inspired by the SOMNI research paper (Uncertainty-Gated Sleep Replay for Episodic Memory Consolidation in Autonomous Agents). This document translates SOMNI's neural network principles into nima-core's embedding/SQLite/LLM architecture.

---

## 1. Architecture Overview

SOMNI-NIMA translates the SOMNI paper's core insight -- that consolidation should target *uncertain* memories, not all memories uniformly -- into nima-core's embedding/SQLite/LLM architecture. The key architectural change is introducing an **uncertainty scorer** that sits upstream of the dream consolidation pipeline and gates which memories enter each processing phase.

### Current Pipeline (linear, uniform)

```
Load 24h memories -> VSA blend -> Pattern detect -> Insight generate -> NER backfill -> Narrative -> Darwinism -> Persist
```

### SOMNI-NIMA Pipeline (three-phase, uncertainty-gated)

```
Phase 0: UNCERTAINTY SCORING
  Score ALL non-ghost memories (not just 24h window)
  Persist uncertainty scores to memory_nodes.uncertainty
  Select top 30% by uncertainty for consolidation

Phase 1: REACTIVATION (replaying uncertain memories)
  Re-embed stale memories with current model
  Traverse Hebbian neighbors to build "activation cohorts"
  Add controlled noise to VSA blend (Gaussian perturbation)

Phase 2: INTEGRATION (anchoring against stable knowledge)
  Pattern detection + insight generation (existing, on gated subset)
  Hebbian strengthening within uncertainty cohorts
  Contrastive anchoring: compare uncertain memories against high-certainty cluster centroids
  Dream generation: VSA-blended synthetic memories from cluster Gaussians

Phase 3: STABILIZATION
  Update uncertainty scores post-consolidation (re-score consolidated memories)
  Mark consolidated memories with consolidation_epoch
  Darwinism (enhanced with uncertainty-aware fitness)
  Delta scoring integration (uncertainty affects decay rate)
  Persist all state
```

### How It Fits Together

```
                         +---------------------------+
                         |   Uncertainty Scorer      |
                         |   (nima_core/dream/       |
                         |    uncertainty_scorer.py)  |
                         +----------+----------------+
                                    |
                          scores all memory_nodes
                                    |
                         +----------v----------------+
                         |   Consolidation Gating    |
                         |   Top 30% by uncertainty  |
                         +----------+----------------+
                                    |
               +--------------------+--------------------+
               |                    |                     |
        +------v------+    +-------v-------+    +--------v--------+
        | REACTIVATION|    | INTEGRATION   |    | STABILIZATION   |
        | Re-embed    |    | Patterns +    |    | Re-score        |
        | Neighbor    |    |   Insights    |    | Update epoch    |
        |   traversal |    | Hebbian       |    | Enhanced Darwin |
        | Noisy VSA   |    |   cohort      |    | Decay adjust    |
        +-------------+    |   strengthen  |    +-----------------+
                           | Dream gen     |
                           | Contrastive   |
                           |   anchor      |
                           +---------------+
```

### Integration Points with Existing Code

| Existing Module | SOMNI-NIMA Touch Point | Nature of Change |
|---|---|---|
| `dream/consolidator.py` (`run()`) | Insert uncertainty scoring; replace linear pipeline with 3-phase | Modified |
| `dream/db_operations.py` (`load_memories()`) | Add `load_uncertain_memories()` | New function |
| `darwinism.py` (`evolve_cluster()`) | Use uncertainty to weight survival fitness | Modified |
| `storage/hebbian_updater.py` (`update_from_query_result()`) | New `strengthen_cohort()` for consolidation cohorts | New method |
| `lucid_moments.py` (`_score_memory()`) | Add certainty bonus to scoring formula | Modified |
| `precognition.py` (`filter_useful_patterns()`) | Weight pattern confidence by source memory certainty | Modified |
| `delta_scorer.py` (`_decayed_strength()`) | Modulate decay rate by uncertainty | Modified |
| `dream/vsa_blender.py` (`blend_dream_vector()`) | New `blend_dream_vector_noisy()` with Gaussian perturbation | New function |
| `storage/unified_db.py` (`_create_schema()`) | Add uncertainty columns to memory_nodes | Schema migration |

---

## 2. Database Schema Changes

### 2a. New columns on `memory_nodes`

```sql
-- Migration: SOMNI-NIMA uncertainty tracking
ALTER TABLE memory_nodes ADD COLUMN uncertainty REAL DEFAULT 0.5;
ALTER TABLE memory_nodes ADD COLUMN consolidation_epoch INTEGER DEFAULT 0;
ALTER TABLE memory_nodes ADD COLUMN last_consolidated INTEGER;  -- epoch ms
ALTER TABLE memory_nodes ADD COLUMN neighbor_mean_sim REAL;     -- cached mean cosine to k-nearest

CREATE INDEX IF NOT EXISTS idx_memory_nodes_uncertainty ON memory_nodes(uncertainty);
CREATE INDEX IF NOT EXISTS idx_memory_nodes_consolidation_epoch ON memory_nodes(consolidation_epoch);
```

### 2b. New table: `somni_consolidation_runs`

```sql
CREATE TABLE IF NOT EXISTS somni_consolidation_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    phase TEXT NOT NULL,           -- 'reactivation' | 'integration' | 'stabilization'
    started_at INTEGER NOT NULL,
    ended_at INTEGER,
    memories_scored INTEGER DEFAULT 0,
    memories_selected INTEGER DEFAULT 0,
    memories_reactivated INTEGER DEFAULT 0,
    memories_integrated INTEGER DEFAULT 0,
    memories_stabilized INTEGER DEFAULT 0,
    uncertainty_threshold REAL,
    dream_memories_generated INTEGER DEFAULT 0,
    hebbian_edges_strengthened INTEGER DEFAULT 0,
    bot_name TEXT
);
```

### 2c. New table: `dream_memories`

```sql
CREATE TABLE IF NOT EXISTS dream_memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_cluster TEXT NOT NULL,   -- JSON array of source memory_node IDs
    text TEXT NOT NULL,
    embedding BLOB,
    uncertainty REAL DEFAULT 0.3,   -- dream memories start moderately certain
    layer TEXT DEFAULT 'dream',
    created_at INTEGER NOT NULL,
    consolidation_session TEXT,
    strength REAL DEFAULT 0.6
);
```

---

## 3. Scoring Formulas

### 3a. Composite Uncertainty Score

```
U(m) = w_iso * U_iso(m) + w_rec * U_rec(m) + w_heb * U_heb(m)
     + w_vol * U_vol(m) + w_drift * U_drift(m)

where:
  w_iso   = 0.30  (embedding isolation)
  w_rec   = 0.20  (recall frequency)
  w_heb   = 0.20  (Hebbian connectivity)
  w_vol   = 0.15  (affect volatility)
  w_drift = 0.15  (embedding drift)
```

### 3b. Embedding Isolation

Memory far from its neighbors is "uncertain" -- the system has not integrated it into a coherent cluster.

```
U_iso(m) = 1.0 - mean_sim_k(m)

where mean_sim_k(m) = (1/k) * SUM(cosine_sim(emb(m), emb(n_i))) for i in 1..k
k = 10 nearest neighbors by cosine similarity
```

### 3c. Recall-Based Uncertainty

Memories never recalled despite being old are uncertain.

```
U_rec(m) = sigmoid(-recall_rate(m) + age_factor(m))

where:
  recall_rate(m) = recall_successes / max(1, recall_total)
  age_factor(m)  = min(1.0, age_days / 30.0)
  sigmoid(x)     = 1 / (1 + exp(-5 * (x - 0.5)))

Special case: if recall_total == 0 AND age_days > 7:
  U_rec = 0.8  (strongly uncertain)
```

### 3d. Hebbian Connectivity

Weakly connected memories have not been integrated into the associative network.

```
U_heb(m) = 1.0 - min(1.0, total_hebbian_weight(m) / 2.0)

SQL: SELECT COALESCE(SUM(weight), 0) FROM hebbian_edges
     WHERE node_a = ? OR node_b = ?
```

### 3e. Affect Volatility

Memories from emotionally unstable periods are less reliably encoded.

```
U_vol(m) = min(1.0, affect_variance(m) / 0.6)

where:
  window = memories within +/- 2 hours of m's timestamp
  affect_variance = mean pairwise L1 distance between affect vectors
```

### 3f. Embedding Drift

Has the memory's neighborhood changed since it was last consolidated?

```
U_drift(m) = |current_mean_sim_k(m) - stored_neighbor_mean_sim(m)|

If no stored value (first consolidation): U_drift = 0.3
```

### 3g. Consolidation Gating

```
threshold = quantile(all_scores, 1.0 - 0.30)  -- top 30%
Selected = {m : U(m) >= threshold}
```

### 3h. Sleep Learning Rate

```
sleep_alpha = 0.03  (30% of awake Hebbian rate 0.1)
w_new = w_old + sleep_alpha * (1 - w_old)
```

### 3i. Dream Memory Generation

For each cluster of 3+ uncertain memories:

```
1. mu = mean(embeddings)
2. sigma = std(embeddings) per dimension
3. dream_embedding = mu + sigma * N(0, 1)
4. LLM: "Combine the themes of [cluster summary] into a novel synthesis"
5. Store with strength=0.6, uncertainty=0.3, layer='dream'
```

### 3j. Enhanced Darwinian Fitness

```
fitness(m) = 0.4 * (1.0 - uncertainty) + 0.4 * strength + 0.2 * min(1.0, len(text)/500)
```

### 3k. Enhanced Lucid Moments Score

```
score(m) = 0.25 * age_gaussian
         + 0.20 * layer_bonus
         + 0.15 * richness
         + 0.15 * warmth
         + 0.15 * (1.0 - uncertainty)
         + 0.10 * consolidation_recency

consolidation_recency = exp(-0.5 * ((days_since_consolidation - 7) / 5)^2)
```

### 3l. Uncertainty-Weighted Precognition

```
confidence = min(freq/10, 1.0) * (0.5 + 0.5 * mean_source_certainty)
```

### 3m. Uncertainty-Modulated Decay

```
effective_decay = DECAY_RATE * (1.0 - 0.5 * (1.0 - uncertainty))
-- Certain memories decay 50% slower
```

---

## 4. Configuration Parameters

```python
SOMNI_ENABLED = True                       # Feature flag
SOMNI_CONSOLIDATION_PERCENTILE = 0.30      # Top 30% by uncertainty
SOMNI_SLEEP_LEARNING_RATE = 0.03           # 30% of awake Hebbian rate
SOMNI_DREAM_RATIO = 0.4                    # Weight on synthetic examples
SOMNI_NOISE_STD = 0.02                     # VSA noise for generalization
SOMNI_SLEEP_EPOCHS = 3                     # Consolidation passes per cycle
SOMNI_K_NEIGHBORS = 10                     # For isolation scoring
SOMNI_MAX_DREAM_MEMORIES = 20              # Cap LLM calls per cycle
SOMNI_MIN_CLUSTER_SIZE = 3                 # Minimum for dream generation
SOMNI_VOLATILITY_WINDOW_HOURS = 2.0        # Affect volatility window
SOMNI_W_ISOLATION = 0.30                   # Uncertainty weight: isolation
SOMNI_W_RECALL = 0.20                      # Uncertainty weight: recall
SOMNI_W_HEBBIAN = 0.20                     # Uncertainty weight: Hebbian
SOMNI_W_VOLATILITY = 0.15                  # Uncertainty weight: volatility
SOMNI_W_DRIFT = 0.15                       # Uncertainty weight: drift
```

---

## 5. Implementation Phases

### Phase 1: Schema + Scorer (~2 days, non-breaking)
- Add migration with new columns on `memory_nodes`
- Create `dream/uncertainty_scorer.py` as standalone module
- Add new tables (`somni_consolidation_runs`, `dream_memories`)
- Add config params
- Run scorer as independent CLI: `python -m nima_core.dream.uncertainty_scorer score`

### Phase 2: Gated Consolidation (~3 days, feature-flagged)
- Create `dream/somni_consolidator.py` wrapping existing `DreamConsolidator`
- Modify `DreamConsolidator.run()` to delegate when `SOMNI_ENABLED=1`
- Implement Phase 1 (Reactivation): re-embedding, neighbor traversal, noisy VSA
- Implement Phase 2 (Integration): existing patterns on gated subset, Hebbian cohorts
- Implement Phase 3 (Stabilization): re-scoring, epoch marking

### Phase 3: Dream Generation + Subsystem Integration (~3 days)
- LLM-based dream memory synthesis from cluster Gaussians
- Enhanced Darwinism fitness, Lucid Moments scoring, Precognition confidence
- Delta scorer decay modulation
- `strengthen_cohort()` on HebbianGraphUpdater

### Phase 4: Tuning + Observability (~1 day)
- Uncertainty distribution histogram in `nima-dream --status`
- SOMNI metrics in dream run reporting
- Weight tuning from real distributions

### Rollback
`SOMNI_ENABLED=0` returns to existing linear pipeline. New columns exist but are ignored. Dream memories are isolated in their own table.

---

## 6. What This Enables

| Capability | Before | After |
|-----------|--------|-------|
| LLM calls per cycle | All memories (100%) | Only uncertain (30%) — 50-70% reduction |
| Memory quality tracking | strength + fe_score only | + uncertainty (orthogonal axis) |
| Generative replay | VSA vector stored but unused | Synthetic dream memories participate in future recall |
| Graph growth | Only from user queries | Also from consolidation cohorts during sleep |
| Drift detection | None | Neighborhood shift flagged for re-integration |
| Decay rates | Uniform for all memories | Certain memories decay 50% slower |
| Lucid moments | Static age curve | Prefers recently-consolidated, meaningful memories |
| Precognition | Equal confidence per pattern | Weighted by source memory certainty |

---

## References

- SOMNI Paper: "Uncertainty-Gated Sleep Replay for Episodic Memory Consolidation in Autonomous Agents" (AutoResearchClaw, 2026)
- Denis et al. 2021 — Sleep spindles consolidate weakly-encoded memories
- van de Ven et al. 2020 — Brain-inspired replay for continual learning
- Kaefer et al. 2022 — Default mode network replay and cascaded memory systems
- Spens & Burgess 2023 — Generative model of memory construction
