# NIMA-claude-mem Integration Analysis

**Date:** 2026-04-12  
**Author:** Nova (Orchestrator)  
**Status:** Research & Architecture  
**Priority:** Memory System Enhancement  

---

## Executive Summary

Analysis of [claude-mem](https://github.com/thedotmack/claude-mem) reveals several session-level memory patterns that could enhance NIMA's cognitive architecture. This document outlines specific integration points where claude-mem's progressive disclosure and lifecycle hooks could strengthen NIMA's retrieval and consolidation layers.

**Key Insight:** claude-mem provides *session continuity* (conversation history, tool observations). NIMA provides *cognitive evolution* (affective learning, self-model growth). The integration would feed session observations into NIMA's consolidation layer for affective tagging and long-term integration.

**License Consideration:** claude-mem is AGPL-3.0 (copyleft). Integration approaches must respect license boundaries—use as external service rather than embedded code.

---

## 1. Progressive Disclosure → NIMA Retrieval Optimization

### Current State
NIMA retrieves memories via hyperbolic embeddings (semantic similarity) but lacks tiered retrieval cost optimization.

### claude-mem Approach
**3-Layer Workflow** (~10x token savings):
```
Step 1: search(query)          → Compact index, 50-100 tokens/result
Step 2: timeline(obs_id)       → Chronological context, variable
Step 3: get_observations(ids)  → Full details, 500-1K tokens/result
```

### NIMA Enhancement
**Tiered Memory Retrieval with Free Energy:**
```python
class ProgressiveRetrieval:
    """
    Optimize retrieval cost using Free Energy principle.
    Minimize: prediction_error + retrieval_cost
    """
    
    TIERS = {
        'index': {
            'source': 'hyperbolic_centroids',  # Cluster centers only
            'cost': 50,  # tokens
            'accuracy': 0.7
        },
        'context': {
            'source': 'vsa_pointers',  # Holographic memory addresses
            'cost': 200,
            'accuracy': 0.85
        },
        'full': {
            'source': 'consolidated_episodes',  # Full episodic memories
            'cost': 800,
            'accuracy': 0.95
        }
    }
    
    def retrieve(self, query: str, budget: int = 1000) -> list[Memory]:
        """
        Progressive retrieval with token budget constraint.
        
        Free Energy minimization:
        - Start with low-cost tier
        - Evaluate prediction error
        - Escalate only if error > threshold
        """
        total_cost = 0
        results = []
        
        for tier_name, tier_config in self.TIERS.items():
            if total_cost + tier_config['cost'] > budget:
                break
            
            tier_results = self.query_tier(query, tier_name)
            prediction_error = self.evaluate_error(query, tier_results)
            
            # Free Energy: error + cost
            free_energy = prediction_error + (tier_config['cost'] / 1000)
            
            if free_energy < self.acceptance_threshold:
                # Good enough—stop here
                results.extend(tier_results)
                break
            else:
                # Need more detail—accumulate and continue
                results.extend(tier_results)
                total_cost += tier_config['cost']
        
        return results
```

**Benefit:** ~10x token savings on memory retrieval without sacrificing accuracy for most queries.

---

## 2. Lifecycle Hooks → NIMA Integration Points

### Current State
NIMA's cognitive loop is internal (wake → perceive → consolidate → dream). No clear integration points for external session management.

### claude-mem Approach
**5 Lifecycle Hooks** for Claude Code:
```
SessionStart         → Load relevant context
UserPromptSubmit     → Prime with relevant memories  
PostToolUse          → Capture observations
Stop                 → Flush pending writes
SessionEnd           → Generate summary, compress
```

### NIMA Enhancement
**Exposed Cognitive Lifecycle for OpenClaw:**
```python
class NimaLifecycleAdapter:
    """
    Bridge NIMA's internal cognitive loop to OpenClaw session lifecycle.
    """
    
    def on_wake(self, mission_context: dict) -> None:
        """
        Called when Nova-hive dispatches agent (equivalent to SessionStart).
        
        Actions:
        - Prime working memory with mission context
        - Load relevant episodic memories
        - Set initial affective tone based on mission type
        """
        self.affective_core.set_baseline(mission_context.get('priority', 'normal'))
        self.working_memory.load_context(mission_context)
        
        # Progressive retrieval: what do I need to know for this mission?
        relevant_memories = self.progressive_retriever.retrieve(
            query=mission_context['goal'],
            budget=500  # Conservative for wake phase
        )
        self.working_memory.prime(relevant_memories)
    
    def on_perceive(self, observation: Observation) -> None:
        """
        Called after each tool use / action (equivalent to PostToolUse).
        
        Actions:
        - Store observation in episodic buffer
        - Tag with current affective state
        - Update prediction models (Free Energy minimization)
        """
        # Tag with affective state at time of observation
        observation.affective_context = self.affective_core.snapshot()
        
        # Add to episodic buffer (not yet consolidated)
        self.episodic_buffer.append(observation)
        
        # Immediate learning: update predictions
        self.free_energy_layer.update(observation)
    
    def on_consolidate(self) -> None:
        """
        Called during idle / end of task (equivalent to SessionEnd).
        
        Actions:
        - Consolidate episodic buffer to long-term
        - Generate session summary
        - Identify patterns for insight generation
        """
        # Consolidation: Free Energy minimization across buffer
        for observation in self.episodic_buffer:
            importance = self.calculate_importance(observation)
            if importance > self.consolidation_threshold:
                self.episodic_store.consolidate(observation)
        
        # Generate session summary (affective + factual)
        summary = self.generate_affective_summary()
        self.semantic_layer.integrate(summary)
        
        # Clear buffer
        self.episodic_buffer.clear()
    
    def on_dream(self) -> None:
        """
        Called during scheduled maintenance (niaghtly/periodic).
        
        Actions:
        - Pattern recognition across recent memories
        - Strange loop self-model updates
        - Hyperbolic embedding reorganization
        """
        # Pattern analysis: what have I learned?
        patterns = self.pattern_recognizer.analyze(
            window=self.config.dream_window
        )
        
        # Update self-model (strange loop)
        self.metacognitive_tier.update_self_model(patterns)
        
        # Semantic reorganization
        self.semantic_layer.optimize_embeddings()
```

**Benefit:** Clear integration points for Nova-hive to manage NIMA instances. Each agent dispatch = wake → perceive → consolidate → dream cycle.

---

## 3. Session Compression → Hierarchical Consolidation

### Current State
NIMA consolidates individual memories but lacks explicit session-level summarization.

### claude-mem Approach
**Automatic session compression using Claude SDK:**
```python
# At session end, generate AI summary
summary = claude.generate_summary(session_observations)
store_compressed(summary)
```

### NIMA Enhancement
**Hierarchical Affective Compression:**
```python
@dataclass
class SessionSummary:
    """Hierarchical memory compression with affective weighting."""
    
    timestamp: datetime
    duration: timedelta
    
    # Factual summary
    key_events: list[str]
    decisions_made: list[Decision]
    outcomes: dict[str, Outcome]
    
    # Affective summary (NIMA-specific)
    dominant_affects: list[AffectState]  # e.g., [SEEKING:0.8, CARE:0.6]
    emotional_arc: list[AffectTransition]  # How feelings changed
    stress_peaks: list[Timestamp]  # When PANIC/RAGE spiked
    
    # Cognitive summary
    insights_gained: list[str]  # New patterns recognized
    self_model_updates: list[SelfModelChange]  # How "I" changed
    
    # Metadata for retrieval
    importance_score: float  # Calculated from affect intensity + novelty
    access_count: int
    last_accessed: datetime

class HierarchicalConsolidation:
    """
    Multi-level memory compression:
    - Hourly: Episodic buffer → Session summaries
    - Daily: Session summaries → Day summaries  
    - Epoch: Day summaries → Era summaries
    """
    
    COMPRESSION_LEVELS = {
        'raw': {'ttl': timedelta(hours=1), 'detail': 'full'},
        'hourly': {'ttl': timedelta(days=7), 'detail': 'summary'},
        'daily': {'ttl': timedelta(days=30), 'detail': 'compressed'},
        'era': {'ttl': None, 'detail': 'archetypal'}  # Permanent
    }
    
    def consolidate_session(self, session: Session) -> SessionSummary:
        """Compress session into affective summary."""
        
        # Factual extraction
        key_events = self.extract_events(session.observations)
        decisions = self.extract_decisions(session.observations)
        
        # Affective analysis
        affect_timeline = [obs.affective_context for obs in session.observations]
        dominant_affects = self.identify_dominant_affects(affect_timeline)
        emotional_arc = self.trace_affective_trajectory(affect_timeline)
        
        # Insight extraction
        insights = self.pattern_recognizer.identify_novel_patterns(
            session.observations,
            baseline=self.semantic_layer.known_patterns
        )
        
        # Importance scoring (affects consolidation priority)
        importance = self.calculate_importance(
            affect_intensity=max(a.intensity for a in affect_timeline),
            novelty=len(insights),
            outcome_success=session.success_rate
        )
        
        return SessionSummary(
            timestamp=session.start_time,
            duration=session.duration,
            key_events=key_events,
            decisions_made=decisions,
            dominant_affects=dominant_affects,
            emotional_arc=emotional_arc,
            insights_gained=insights,
            importance_score=importance
        )
```

**Benefit:** More efficient long-term storage, faster retrieval of distant memories, preservation of emotional context across time scales.

---

## 4. Hybrid Search → Multi-Modal Retrieval

### Current State
NIMA uses hyperbolic embeddings (semantic similarity) for episodic retrieval.

### claude-mem Approach
**FTS5 (keyword) + Chroma (vector) = hybrid search:**
```python
# Keyword for exact matches
fts_results = sqlite_fts5.search("AgentRegistry")

# Vector for semantic similarity  
vector_results = chroma.search("authentication system")

# Combine with ranking
final_results = rank_combine(fts_results, vector_results)
```

### NIMA Enhancement
**Multi-Modal Memory Retrieval:**
```python
class MultiModalRetrieval:
    """
    Combine multiple retrieval strategies:
    - Keyword: Exact symbol/code matches
    - Semantic: Hyperbolic embeddings
    - Affective: Emotional context matching
    - Temporal: Time-based queries
    """
    
    def retrieve(
        self,
        query: str,
        affect_filter: Optional[list[AffectType]] = None,
        time_range: Optional[tuple[datetime, datetime]] = None,
        modality_weights: dict = None
    ) -> list[Memory]:
        """
        Multi-modal retrieval with weighted combination.
        """
        weights = modality_weights or {
            'keyword': 0.3,
            'semantic': 0.4,
            'affective': 0.2,
            'temporal': 0.1
        }
        
        results = []
        
        # Keyword search (exact matches for code/symbols)
        if weights['keyword'] > 0:
            keyword_results = self.keyword_index.search(query)
            results.extend(self.score_results(keyword_results, weights['keyword']))
        
        # Semantic search (hyperbolic embeddings)
        if weights['semantic'] > 0:
            query_embedding = self.embed(query)
            semantic_results = self.hyperbolic_index.search(query_embedding)
            results.extend(self.score_results(semantic_results, weights['semantic']))
        
        # Affective search (emotional context)
        if affect_filter and weights['affective'] > 0:
            affect_results = self.affective_index.search(affect_filter)
            results.extend(self.score_results(affect_results, weights['affective']))
        
        # Temporal filter
        if time_range:
            results = [r for r in results if time_range[0] <= r.timestamp <= time_range[1]]
        
        # Rank by combined score
        return sorted(results, key=lambda m: m.combined_score, reverse=True)
```

**Benefit:** Faster exact lookups for code symbols, better semantic similarity, emotional context retrieval, temporal queries ("what was I working on yesterday?").

---

## 5. Token Cost Visibility → Metacognitive Resource Management

### Current State
NIMA's Free Energy layer minimizes prediction error but doesn't track resource costs.

### claude-mem Approach
**Explicit token cost tracking at each retrieval layer:**
```
Search results: 5 items (estimated 250 tokens)
Timeline context: 3 observations (estimated 600 tokens)
Full details: 2 items (estimated 1000 tokens)
```

### NIMA Enhancement
**Metacognitive Resource Awareness:**
```python
@dataclass
class RetrievalCost:
    """Cost of memory operations for metacognitive monitoring."""
    tokens: int
    compute_time: float  # milliseconds
    energy_estimate: float  # arbitrary units
    
    def total_cost(self) -> float:
        # Weighted combination
        return (
            self.tokens * 0.001 +  # Token cost
            self.compute_time * 0.01 +  # Latency cost
            self.energy_estimate * 0.1  # Energy cost
        )

class MetacognitiveResourceManager:
    """
    Strange loop extension: monitor and optimize resource usage.
    """
    
    def __init__(self):
        self.daily_budget = {
            'tokens': 1_000_000,
            'compute_ms': 10_000,
            'retrievals': 1000
        }
        self.used_today = {k: 0 for k in self.daily_budget}
    
    def should_retrieve(self, estimated_cost: RetrievalCost) -> bool:
        """
        Metacognitive decision: is this retrieval worth the cost?
        
        Similar to how humans decide "is it worth trying to remember?"
        """
        # Check budget
        if self.used_today['tokens'] + estimated_cost.tokens > self.daily_budget['tokens']:
            return False
        
        # Free Energy: expected_information_gain - retrieval_cost
        expected_gain = self.estimate_information_gain(query)
        net_value = expected_gain - estimated_cost.total_cost()
        
        # Metacognitive confidence: am I sure this retrieval is needed?
        confidence = self.metacognitive_tier.confidence(query)
        
        return net_value > 0 and confidence > 0.5
    
    def log_retrieval(self, cost: RetrievalCost, success: bool) -> None:
        """Track actual costs for learning."""
        self.used_today['tokens'] += cost.tokens
        self.used_today['compute_ms'] += cost.compute_time
        self.used_today['retrievals'] += 1
        
        # Learn: update cost estimation models
        self.update_cost_models(cost, success)
```

**Benefit:** Self-aware memory system that knows when to stop searching—"this is taking too long, I'll make do with what I have."

---

## 6. Observation Capture → Granular Episodic Logging

### Current State
NIMA stores consolidated memories but lacks granular "observations" that led to them.

### claude-mem Approach
**Captures every tool use with full context:**
```json
{
  "timestamp": "2026-04-12T23:30:00Z",
  "tool": "file_read",
  "input": {"path": "src/auth.py"},
  "output": "...file contents...",
  "context": {...}
}
```

### NIMA Enhancement
**Rich Observation Logging with Causal Links:**
```python
@dataclass
class RichObservation:
    """
    Granular observation with causal and affective context.
    """
    timestamp: datetime
    
    # What happened
    observation_type: str  # "action", "perception", "reflection", "social"
    content: str
    
    # Context
    working_memory_state: dict  # What was in WM at the time
    affective_state: AffectiveSnapshot  # How I felt
    strange_loop_depth: int  # Metacognitive recursion level
    
    # Outcome
    outcome: Outcome  # success, failure, partial, unknown
    affective_shift: Optional[AffectTransition]  # Did this change how I feel?
    
    # Causal links
    triggered_by: Optional[ObservationID]  # What led to this?
    led_to: list[ObservationID]  # What did this cause?
    
    # Learning
    insight_generated: Optional[str]  # New pattern recognized
    free_energy_delta: float  # Change in prediction error
    
    def explain(self) -> str:
        """Generate human-readable explanation of this observation."""
        return (
            f"At {self.timestamp}, while feeling {self.affective_state.describe()}, "
            f"I {self.observation_type} '{self.content[:50]}...' "
            f"which {self.outcome.value} "
            f"and made me feel {self.affective_shift.describe() if self.affective_shift else 'unchanged'}."
        )

class CausalObservationGraph:
    """
    Graph of observations with causal links for explainability.
    """
    
    def explain_memory(self, memory_id: MemoryID) -> str:
        """
        Answer: "Why do I remember this?"
        
        Trace back through causal graph to find root cause.
        """
        memory = self.memories[memory_id]
        
        # Find originating observations
        root_observations = self.find_roots(memory.observation_ids)
        
        # Build explanation
        explanation = f"I remember this because:\n"
        for obs in root_observations:
            explanation += f"  - {obs.explain()}\n"
        
        # Add affective significance
        if memory.affective_tags:
            explanation += f"\nIt was emotionally significant: {memory.affective_tags}"
        
        return explanation
```

**Benefit:** Explainable memory system—"I remember this because X happened while I was feeling Y, which led to Z."

---

## Integration Architecture

```
┌─────────────────────────────────────────────────────────────────────────┐
│  OpenClaw / Nova-hive                                                    │
│  └── Session Management (claude-mem domain)                             │
│      ├── Agent dispatch → NIMA wake()                                   │
│      ├── Tool execution → NIMA perceive()                               │
│      ├── Task completion → NIMA consolidate()                           │
│      └── Scheduled maintenance → NIMA dream()                           │
├─────────────────────────────────────────────────────────────────────────┤
│  claude-mem (AGPL-3.0 — external service)                               │
│  ├── Captures session observations                                      │
│  ├── Provides search/timeline/get_observations API                      │
│  └── Maintains session continuity across restarts                       │
├─────────────────────────────────────────────────────────────────────────┤
│  NIMA-Core (your architecture)                                          │
│  ├── Affective Core (Panksepp's 7 affects)                              │
│  ├── Metacognitive Tier (strange loop)                                  │
│  ├── Episodic Memory (VSA + holographic)                                │
│  │   └── NEW: RichObservation logging                                   │
│  ├── Semantic Layer (hyperbolic embeddings)                             │
│  │   └── NEW: Multi-modal retrieval                                     │
│  ├── Consolidation Layer (Free Energy)                                  │
│  │   └── NEW: Hierarchical compression                                  │
│  └── NEW: Metacognitive Resource Manager                                │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## License Considerations

**claude-mem is AGPL-3.0 (copyleft).**

This means:
- If you embed/modify claude-mem code → must open-source your derivatives
- If you use claude-mem as external service → no license contagion

**Recommended approach:**
1. Run claude-mem as separate service (worker on port 37777)
2. NIMA calls claude-mem API for session-level persistence
3. NIMA adds cognitive layer on top (no code mixing)
4. Your NIMA code remains under your preferred license

---

## Implementation Phases

### Phase 1: Progressive Retrieval (Week 1-2)
- Implement tiered retrieval (index → context → full)
- Add Free Energy + token cost optimization
- Benchmark retrieval accuracy vs. cost

### Phase 2: Lifecycle Integration (Week 3-4)
- Expose NIMA lifecycle hooks (wake/perceive/consolidate/dream)
- Integrate with Nova-hive dispatch system
- Test end-to-end session continuity

### Phase 3: Hierarchical Compression (Week 5-6)
- Implement session summaries with affective weighting
- Add hourly/daily/epoch consolidation levels
- Build compression quality metrics

### Phase 4: Multi-Modal Search (Week 7-8)
- Add keyword index for exact matches
- Implement affect-tagged retrieval
- Combine semantic + keyword + affective search

### Phase 5: Observability (Week 9-10)
- Build NIMA telemetry dashboard
- Add metacognitive resource monitoring
- Implement retrieval cost tracking

---

## Open Questions

1. **License:** Confirm external-service approach satisfies AGPL compliance
2. **Privacy:** How to handle sensitive observations in shared claude-mem?
3. **Conflict:** What if claude-mem's session summary conflicts with NIMA's consolidation?
4. **Scale:** Can hierarchical compression handle years of continuous operation?
5. **Sync:** How to align claude-mem's session model with NIMA's dream cycles?

---

## Comparison: Octopoda vs. claude-mem for NIMA

| Feature | Octopoda | claude-mem |
|---------|----------|------------|
| **Scope** | Operational persistence | Session continuity |
| **Storage** | SQLite/PostgreSQL | SQLite + Chroma |
| **Search** | Vector + keyword | Vector + FTS5 |
| **Hooks** | Agent lifecycle | Claude Code lifecycle |
| **Compression** | AI summarization | Tiered disclosure |
| **License** | MIT (permissive) | AGPL-3.0 (copyleft) |
| **Best for** | Multi-agent infra | Session history |

**Recommendation:**
- **Octopoda** → If building multi-agent operational layer
- **claude-mem** → If session-to-session continuity is priority
- **Both** → Octopoda for ops, claude-mem for session history, NIMA for cognition

---

## Summary

claude-mem teaches NIMA:
1. **Progressive disclosure** — tiered retrieval saves resources
2. **Lifecycle hooks** — clear integration points with orchestration
3. **Hierarchical compression** — efficient long-term storage
4. **Hybrid search** — multiple retrieval modalities
5. **Resource awareness** — metacognitive cost tracking
6. **Rich observations** — explainable memory provenance

**Integration approach:** Use claude-mem as external service for session-level persistence. Feed observations into NIMA's consolidation layer for affective tagging and cognitive growth.

**License-safe architecture:** External service boundary preserves your licensing flexibility.

---

**Next Step:** Lilu to review and decide which features align with nima-core roadmap and whether claude-mem integration is worth the AGPL complexity.
