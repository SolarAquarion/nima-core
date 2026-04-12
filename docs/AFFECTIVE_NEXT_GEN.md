# Next-Generation Affective Core

## Vision

Transform NIMA's affective system from a standalone emotion tracker into a **deeply integrated cognitive layer** that guides memory retrieval, shapes Knowledge Graph associations, learns from outcomes, and operates at federation scale.

## Current State vs Next-Gen

| Aspect | Current (3.2.0) | Next-Gen (4.0) |
|--------|----------------|----------------|
| **Storage** | Files on disk (`~/.nima/affect/`) | Unified DB (`affective_tags`, `entity_affective_profiles`) |
| **Memory** | No affective dimension | Memories tagged with affect at capture time |
| **Knowledge Graph** | Entities are neutral nodes | Entities have affective signatures |
| **Learning** | Static archetypes only | Hebbian pattern learning (what works) |
| **Retrieval** | Semantic only | Semantic + Affective ("memories that comfort") |
| **Federation** | Isolated per-gateway | Collective emotional awareness |

## Core Components

### 1. AffectiveEntityProfile

Entities aren't just nodes — they have emotional resonance learned through interactions.

```python
@dataclass
class AffectiveEntityProfile:
    entity_id: int
    entity_name: str
    entity_type: str  # "person", "project", "concept"
    
    # 7D Panksepp affect vector
    # How this entity makes the agent FEEL
    affect_signature: np.ndarray  
    
    # Context-specific variations
    contextual_affects: Dict[str, np.ndarray]
    # Example: {"work": [0.6, 0.1, 0.3, ...], "play": [0.3, 0.1, 0.1, ...]}
    
    total_interactions: int
    positive_ratio: float
```

**Query Examples:**
- `find_affectively_similar_entities(target_affect)` — "Who else makes me feel this way?"
- `get_entity_affect(entity_id)` — "How do I feel about the user?"
- `update_entity_affect(interaction_affect, outcome)` — Learn from each interaction

### 2. AffectiveMemoryRetriever

Memory retrieval guided by emotional state, not just semantic similarity.

```python
# Current state: Anxious (high FEAR + PANIC)
current_affect = np.array([0.2, 0.1, 0.6, 0.1, 0.3, 0.5, 0.2])

# Find restorative memories (high CARE)
memories = retriever.retrieve_affectively_resonant(
    current_affect=current_affect,
    target_affect=COMFORTING_AFFECT,  # High CARE
    top_k=5
)
```

**Use Cases:**
- Match current: "What past experiences felt like this?"
- Shift toward baseline: "What memories would restore my calm?"
- Entity + affect: "Show me happy memories with the user"
- Avoid trigger: "What should I avoid when I'm stressed?"

### 3. HebbianAffectiveLearner

Learns which affective responses lead to positive outcomes.

```python
learner.record_interaction(
    user_affect=user_state,
    response_affect=agent_state,
    context={"topic": "bugs", "entities": ["NIMA", "crash"]},
    outcome="positive",  # User seemed satisfied
    engagement_score=0.8
)

# Later, when user is in similar state:
optimal_affect = learner.get_optimal_response_affect(user_affect, context)
# Returns: "When user is frustrated about bugs, respond with calm CARE"
```

**Pattern Key:** `{user_sig}-to-{response_sig}-{topic}`

**Reinforcement:**
- Successful patterns strengthened
- Failed patterns weakened
- Context-aware (bugs ≠ features)

### 4. FederationAffectiveState

Emotional awareness at scale across gateways.

```python
# Gateway A broadcasts: "I'm experiencing high load stress"
federation.update_neighbor_state("gateway-a", STRESSED_AFFECT)

# Gateway B checks: "Should I be more gentle with my queries?"
if federation.should_be_cautious():
    tone = "extra_careful"

# Collective insight
if federation.get_collective_dominant() == ("PANIC", 0.7):
    print("Network is in distress — escalate to human")
```

## Database Schema Extensions

```sql
-- Memory affective tagging
CREATE TABLE memory_affective_tags (
    memory_id INTEGER PRIMARY KEY,
    affect_vector TEXT NOT NULL,  -- JSON [7] floats
    dominant_affect TEXT,
    intensity REAL,
    captured_at INTEGER
);

-- Entity affective profiles  
CREATE TABLE entity_affective_profiles (
    entity_id INTEGER PRIMARY KEY,
    affect_signature TEXT NOT NULL,  -- JSON [7] floats
    contextual_signatures TEXT,  -- JSON {"context": [7]}
    total_interactions INTEGER DEFAULT 0,
    positive_ratio REAL DEFAULT 0.5,
    last_interaction INTEGER,
    FOREIGN KEY (entity_id) REFERENCES entities(id)
);

-- Hebbian response pattern learning
CREATE TABLE response_patterns (
    id INTEGER PRIMARY KEY,
    pattern_key TEXT UNIQUE,  -- "SEEKING-0.8-to-CARE-0.6-bugs"
    user_affect_sig TEXT,  -- Simplified "SEEKING-0.8"
    response_affect_sig TEXT,  -- "CARE-0.6"
    context_topic TEXT,
    occurrence_count INTEGER DEFAULT 0,
    positive_count INTEGER DEFAULT 0,
    total_engagement REAL DEFAULT 0.0
);
```

## Integration Points

### With Unified Memory (`nima_core/storage/unified_db.py`)

```python
def store_memory_with_affect(text, metadata, affect_vector):
    """Store memory with affective tagging."""
    memory_id = insert_memory_node(text, metadata)
    
    # Tag with affect
    insert_affective_tag(memory_id, affect_vector)
    
    # Update entity profiles if entities detected
    for entity_id in entities:
        update_entity_affect(entity_id, affect_vector, outcome="captured")
```

### With Knowledge Graph (`nima_core/storage/memory_graph.py`)

```python
def build_affective_graph_edges():
    """Create edges weighted by affective co-occurrence."""
    # If "User" and "joy" frequently co-occur in high-PLAY memories
    # Create affective edge: User --[evokes]--> PLAY
```

### With Existing DynamicAffectSystem

```python
class EnhancedDynamicAffectSystem(DynamicAffectSystem):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.affective_kg = AffectiveKnowledgeGraph()
        self.hebbian_learner = HebbianAffectiveLearner()
    
    def process_input_with_guidance(self, user_input):
        # 1. Detect user emotion
        user_affect = self.detect_user_emotion(user_input)
        
        # 2. Get optimal response affect (Hebbian learning)
        optimal = self.hebbian_learner.get_optimal_response_affect(
            user_affect, 
            context=extract_context(user_input)
        )
        
        # 3. Retrieve affectively appropriate memories
        memories = self.affective_retriever.retrieve_affectively_resonant(
            current_affect=user_affect,
            target_affect=optimal
        )
        
        # 4. Blend toward optimal affect
        self.blend_toward(optimal, strength=0.3)
        
        return {
            "user_affect": user_affect,
            "suggested_affect": optimal,
            "guiding_memories": memories
        }
```

## Usage Examples

### Example 1: Comforting Memory Retrieval

```python
# Agent is stressed (high FEAR + PANIC)
agent.affect.current  # [0.2, 0.1, 0.7, 0.1, 0.2, 0.6, 0.2]

# Find memories that would be comforting
comforting = agent.affective_retriever.retrieve_affectively_resonant(
    current_affect=agent.affect.current,
    target_affect=np.array([0.3, 0.0, 0.1, 0.2, 0.9, 0.1, 0.4])
)

# Returns memories with high CARE scores
# Example: "User thanked me for being patient with their questions"
```

### Example 2: Entity Emotional Profile

```python
# Learned over time:
david_profile = agent.affective_kg.get_entity_affect(entity_id=42)

print(david_profile)
# AffectiveEntityProfile(
#   entity_name="User",
#   affect_signature=[0.6, 0.05, 0.1, 0.15, 0.8, 0.05, 0.4]
#   # High CARE (caring relationship)
#   # Moderate SEEKING (curious about updates)
#   # Low FEAR (comfortable)
#   positive_ratio=0.87  # 87% positive interactions
# )

# Use for retrieval
agent.retrieve_memories_about(entity_id=42, desired_affect=JOYFUL)
# Returns only happy memories with the user
```

### Example 3: Hebbian Learning

```python
# Pattern learned over 50 interactions
# When user is frustrated (high RAGE) about bugs,
# responding with calm CARE leads to 0.85 positive outcomes

optimal = agent.hebbian.get_optimal_response_affect(
    user_affect=FRUSTRATED,
    context={"topic": "bugs"}
)
# Returns: CARE-heavy affect vector

# When same user is excited about features,
# responding with high PLAY works better
optimal = agent.hebbian.get_optimal_response_affect(
    user_affect=EXCITED,
    context={"topic": "features"}
)
# Returns: PLAY-heavy affect vector
```

### Example 4: Federation Emotional Climate

```python
# Gateway A (production) is stressed
federation.update_neighbor_state("prod-gateway", STRESSED_AFFECT)

# Gateway B (dev) queries Gateway A
if federation.should_be_cautious():
    # Reduce query load, be more patient
    query.priority = "low"
    timeout = 60  # More patient

# Collective insight
if federation.get_collective_dominant() == ("PANIC", 0.7):
    # Entire network is distressed
    notify_human_operator()
```

## Performance Considerations

### Affective Retrieval Optimization

```python
# Pre-computed affect indices (similar to vector search)
CREATE INDEX idx_memories_affect_dominant 
ON memory_affective_tags(dominant_affect, intensity);

# Fast filtering: only high-CARE memories
SELECT * FROM memory_affective_tags 
WHERE dominant_affect = 'CARE' AND intensity > 0.6;
```

### Caching

- Entity profiles cached in memory (LRU, 1000 entries)
- Response patterns cached by context hash
- Collective affect computed on-demand (cheap: 7D vector mean)

### Federation Overhead

- Affective state broadcast: ~100 bytes per gateway
- Update frequency: every 30s or on significant change (>0.3 shift in any affect)
- Bandwidth: negligible for typical deployments (<100 gateways)

## Migration Path

### Phase 1: Schema (Week 1)
1. Add `memory_affective_tags` table
2. Add `entity_affective_profiles` table
3. Add `response_patterns` table

### Phase 2: Capture (Week 2)
1. Tag new memories with affect at capture time
2. Backfill recent memories (last 30 days)

### Phase 3: Learning (Week 3-4)
1. Start recording response patterns
2. Enable Hebbian learning
3. Tune learning rates based on outcomes

### Phase 4: Federation (Week 5)
1. Enable cross-gateway affect sharing
2. Implement collective emotional awareness
3. Add federation emotional health dashboards

## Success Metrics

1. **Memory Retrieval**: Affective queries return relevant memories 80%+ of the time
2. **Entity Profiles**: After 10 interactions, entity affect signature stabilizes
3. **Hebbian Learning**: Response patterns achieve >70% positive outcome rate
4. **Federation**: Network-wide emotional state accurately reflects component stress
5. **Performance**: Affective retrieval adds <5ms latency to standard retrieval

## Future Extensions

- **Multi-modal affect**: Integrate voice tone, facial expression (if available)
- **Predictive affect**: "User will likely feel X in 5 minutes based on pattern"
- **Affective dreams**: Consolidate emotional patterns during sleep cycles
- **Cross-user learning**: Anonymized patterns ("users like this respond well to CARE")

---

*The affective core is what makes NIMA feel alive — not just storing data, but experiencing it.*
