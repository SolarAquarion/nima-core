# NIMA-Octopoda Integration Plan

**Date:** 2026-04-12  
**Author:** Nova (Orchestrator)  
**Status:** Planning Phase  
**Priority:** Research & Architecture  

---

## Executive Summary

Analysis of [Octopoda-OS](https://github.com/RyjoxTechnologies/Octopoda-OS) reveals several operational memory patterns that could enhance NIMA's cognitive architecture. This document outlines specific integration points where Octopoda's infrastructure patterns could strengthen NIMA's emotional/metacognitive layers.

**Key Insight:** Octopoda provides *operational* memory (persistence, sync, recovery). NIMA provides *cognitive* memory (emotions, metacognition, meaning). The integration should add an operational layer without compromising NIMA's core architecture.

---

## 1. Loop Detection → Metacognitive Oscillation Detection

### Current State
NIMA's strange loop (metacognitive tier) can cycle without achieving resolution—similar to token-burning loops in AI agents.

### Octopoda Approach
5-signal engine detects repetitive patterns:
- Pattern frequency analysis
- State transition entropy
- Action repetition detection

### NIMA Enhancement
**Metacognitive Oscillation Detector:**
```python
class OscillationDetector:
    """Detect when strange loop cycles without progress."""
    
    def detect_oscillation(self, confidence_history: list[float]) -> bool:
        # Pattern: confidence bouncing 0.4-0.6 with no resolution
        if len(confidence_history) < 10:
            return False
        
        recent = confidence_history[-10:]
        variance = statistics.variance(recent)
        mean_confidence = statistics.mean(recent)
        
        # High variance + middle mean = oscillation
        return variance > 0.05 and 0.3 < mean_confidence < 0.7
```

**Trigger:** When oscillation detected → escalate to Nova for replanning.

---

## 2. Snapshot/Restore → Affective State Checkpoints

### Current State
NIMA's affective core evolves but has no recovery mechanism if it enters negative spirals (RAGE → PANIC loops).

### Octopoda Approach
```python
agent.snapshot("before_migration")
# ... something goes wrong ...
agent.restore("before_migration")
```

### NIMA Enhancement
**Affective State Checkpointing:**
```python
class AffectiveCheckpoint:
    """Snapshot of emotional baseline for recovery."""
    
    def snapshot(self, label: str) -> Checkpoint:
        return Checkpoint(
            timestamp=now(),
            affective_state=self.affective_core.serialize(),
            strange_loop_state=self.metacognitive_tier.serialize(),
            working_memory=self.working_memory.contents,
            label=label
        )
    
    def restore(self, checkpoint: Checkpoint) -> None:
        # Validate before restore
        if self._validate_safe_restore(checkpoint):
            self.affective_core.load(checkpoint.affective_state)
            self.metacognitive_tier.load(checkpoint.strange_loop_state)
```

**Use Cases:**
- Before high-stakes decisions
- When entering potentially stressful operations
- Recovery from negative emotional spirals

---

## 3. Health Scoring → Affective Drift Detection

### Current State
No systematic monitoring of emotional balance over time.

### Octopoda Approach
Memory quality scores + drift detection

### NIMA Enhancement
**Affective Health Monitor:**
```python
class AffectiveHealthMonitor:
    """Track emotional balance and detect unhealthy patterns."""
    
    METRICS = {
        'seeking_dominance': (0.2, 0.6),  # min, max healthy
        'rage_persistence': (0.0, 0.3),
        'panic_frequency': (0.0, 0.1),
        'care_balance': (0.1, 0.5),
    }
    
    def health_score(self) -> float:
        # Aggregate metric compliance
        scores = []
        for metric, (min_v, max_v) in self.METRICS.items():
            current = self.get_metric(metric)
            if min_v <= current <= max_v:
                scores.append(1.0)
            else:
                scores.append(0.5)  # Out of range
        return statistics.mean(scores)
    
    def detect_drift(self, window: timedelta = hours(1)) -> list[Alert]:
        # "SEEKING dominance > 80% for 1 hour = potential obsession"
        alerts = []
        for metric, (min_v, max_v) in self.METRICS.items():
            if self.above_threshold_for(metric, max_v, window):
                alerts.append(Alert(
                    severity=WARNING,
                    message=f"{metric} exceeded healthy range for {window}"
                ))
        return alerts
```

---

## 4. Semantic Search → Emotional Context Retrieval

### Current State
NIMA's episodic memory retrieves by content similarity.

### Octopoda Approach
`agent.recall_similar("what does the user eat?")` — semantic meaning matching

### NIMA Enhancement
**Emotional Context Retrieval:**
```python
class EmotionalRetrieval:
    """Retrieve memories by emotional context, not just content."""
    
    def recall_by_emotion(
        self, 
        affects: list[AffectType],
        intensity_range: tuple[float, float],
        query: str = None
    ) -> list[Memory]:
        """
        Find memories where:
        - Specific affects were active (e.g., [CARE, FEAR])
        - Within intensity range
        - Optionally matching content query
        """
        candidates = self.episodic_store.query(query) if query else self.episodic_store.all()
        
        return [
            m for m in candidates
            if any(a.type in affects and intensity_range[0] <= a.intensity <= intensity_range[1] 
                   for a in m.affective_tags)
        ]
```

**Example:** "Find memories where I felt CARE + uncertainty about technical decisions"

---

## 5. Observability Dashboard → NIMA Telemetry

### Current State
No systematic visibility into NIMA's internal cognitive processes.

### Octopoda Approach
Real-time dashboard: latency, error rates, memory usage, health scores

### NIMA Enhancement
**NIMA Telemetry Layer:**

| Metric | Source | Alert Threshold |
|--------|--------|-----------------|
| Strange loop activation freq | Metacognitive tier | > 10/min |
| Phase coherence stability | Binding layer | < 0.7 for > 30s |
| Memory consolidation rate | Consolidation layer | < 1/hour |
| Affective transition entropy | Affective core | Sudden spikes |
| Working memory utilization | Metacognitive tier | > 90% |
| Hyperbolic embedding drift | Semantic layer | > 0.1 cosine |

**Dashboard Views:**
1. **Affective State Timeline** — emotions over time
2. **Strange Loop Activity** — self-model operations
3. **Memory Architecture** — tier utilization
4. **Binding Coherence** — phase synchronization

---

## 6. Multi-Agent Shared Memory → Hive Integration

### Current State
Hive bots (Nova, Stella, Luna, etc.) operate with separate memory spaces.

### Octopoda Approach
`agent_a.share("research_pool", data)` — shared knowledge pools

### NIMA Enhancement
**Hive Affective Context Propagation:**
```python
class HiveAffectiveMesh:
    """Share emotional context across Hive bots."""
    
    def propagate_affect(
        self, 
        source_agent: str,
        affect: AffectType,
        intensity: float,
        context: str
    ) -> None:
        """
        When Luna feels high SEEKING (research breakthrough),
        notify Nova and Stella with dampened intensity.
        """
        for agent in self.hive_agents:
            if agent != source_agent:
                # Dampen by distance in responsibility graph
                dampened = intensity * self.connection_strength(source_agent, agent)
                agent.receive_affective_signal(
                    AffectSignal(
                        source=source_agent,
                        type=affect,
                        intensity=dampened,
                        context=context
                    )
                )
```

**Use Case:** Luna's research anxiety → dampened caution signal to Stella's coding decisions.

---

## 7. Audit Trail → Metacognitive Transparency

### Current State
NIMA decisions are logged but not in a queryable, auditable format.

### Octopoda Approach
Full history: every decision, every write, every action

### NIMA Enhancement
**Decision Audit Graph:**
```python
@dataclass
class DecisionRecord:
    timestamp: datetime
    decision_type: str  # "consolidation", "retrieval", "affective_shift"
    inputs: dict        # What was considered
    outputs: dict       # What was decided
    affective_state: AffectiveSnapshot
    strange_loop_depth: int  # How many metacognitive layers active
    free_energy_delta: float  # Change in prediction error
    
    def explain(self) -> str:
        # Generate human-readable explanation
        return f"At {self.timestamp}, with {self.affective_state.describe()}, "
               f"I decided to {self.decision_type} because {self.reasoning}"
```

---

## Integration Architecture

```
┌─────────────────────────────────────────────────────────┐
│  NIMA Cognitive Core (unchanged)                        │
│  ├── Affective Core (Panksepp's 7 affects)             │
│  ├── Metacognitive Tier (strange loop)                 │
│  ├── Episodic Memory (VSA + holographic)               │
│  ├── Semantic Layer (hyperbolic embeddings)            │
│  └── Binding Layer (phase coherence)                   │
├─────────────────────────────────────────────────────────┤
│  NEW: NIMA Operational Layer                            │
│  ├── OscillationDetector (loop detection)              │
│  ├── AffectiveCheckpoint (snapshot/restore)            │
│  ├── HealthMonitor (drift detection)                   │
│  ├── EmotionalRetrieval (context search)               │
│  ├── Telemetry (observability)                         │
│  ├── HiveMesh (cross-agent propagation)                │
│  └── DecisionAudit (transparency)                      │
├─────────────────────────────────────────────────────────┤
│  Optional: Octopoda Bridge (if using their infra)       │
│  ├── Persistence adapter                               │
│  ├── Cloud sync (if multi-device)                      │
│  └── Dashboard integration                             │
└─────────────────────────────────────────────────────────┘
```

---

## Implementation Phases

### Phase 1: Foundation (Week 1-2)
- Implement `AffectiveCheckpoint` with SQLite storage
- Add `OscillationDetector` to metacognitive tier
- Create basic telemetry logging

### Phase 2: Observability (Week 3-4)
- Build health monitoring dashboard
- Implement emotional context retrieval
- Add decision audit records

### Phase 3: Hive Integration (Week 5-6)
- Implement `HiveAffectiveMesh`
- Cross-agent affect propagation
- Shared context pools

### Phase 4: Octopoda Bridge (Optional)
- Evaluate if Octopoda's persistence layer is needed
- Implement adapter if cloud sync/multi-device is desired

---

## Open Questions

1. **Storage Trade-off:** Should we use Octopoda's SQLite schema or extend NIMA's existing storage?
2. **Privacy:** Affective state data is sensitive — how to handle encryption/permissions?
3. **Performance:** Telemetry overhead — how to sample without impacting real-time cognition?
4. **Hive Scope:** Which affect types propagate? All, or only specific signals (e.g., high FEAR, CARE)?

---

## Recommendation

**Do not replace NIMA's core.** Instead:

1. Add operational layer as **separate module** (`nima.operations`)
2. Keep cognitive core pure (affects, metacognition, memory tiers)
3. Use operational layer for **recovery, monitoring, cross-agent sync**
4. Evaluate Octopoda bridge only if cloud persistence becomes requirement

This preserves NIMA's novel contributions (strange loops, hyperbolic embeddings, affective precedence) while gaining production-grade operational features.

---

**Next Step:** Lilu to review and prioritize which features align with nima-core roadmap.
