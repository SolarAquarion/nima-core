# NIMA Plugin Architecture - Simplified Proposal

## Executive Summary

Three open PRs attempt to add extensibility to NIMA:
- **#105**: Full plugin system (5 plugin types)
- **#104**: Performance optimization (reverse index)
- **#103**: Code cleanup (magic numbers)

**Problem:** #105 is over-engineered and has bugs. We should simplify.

---

## What We Actually Need

### 1. Plugin System (from #105)

**Core need:** Allow custom:
- Scorers (how memories compete)
- Embedders (how we represent memories)
- Filters (what gets recalled)
- Affect models (how emotions work)

**Simplified approach:**

```python
# Single Plugin interface, not 5 separate ones
class NIMAPlugin(Protocol):
    name: str
    version: str
    
    def initialize(self, config: dict) -> None: ...
    def shutdown(self) -> None: ...

# Scorer plugin example
class ScorerPlugin(NIMAPlugin):
    def score_memory(self, memory: Dict, context: Dict) -> float:
        """Return importance score 0-1"""
        pass

# Registry, not Manager - keep it simple
class PluginRegistry:
    def get(self, plugin_type: str, name: str) -> Optional[NIMAPlugin]: ...
    def list(self, plugin_type: str) -> List[NIMAPlugin]: ...
```

**Why simpler:**
- One `NIMAPlugin` protocol instead of 5 separate base classes
- Registry pattern (read-only after startup) instead of Manager (dynamic lifecycle)
- No entry point discovery for v1 - just explicit registration
- No hot-reload, no complex lifecycle

### 2. Performance Optimization (from #104)

**Core need:** Faster memory lookups

**Current state:** 
- `block_to_memories` - block → list of memories
- Need: reverse index memory → list of blocks

**The bug in PR #104:**
```python
# WRONG - creates empty entries
for block_idx in self.memory_to_blocks[mem_id]:  # defaultdict auto-creates!

# CORRECT
for block_idx in self.memory_to_blocks.get(mem_id, ()):
```

**Full change needed:**
```python
class SparseBlockMemory:
    def __init__(self):
        self.block_to_memories: Dict[int, Set[int]] = defaultdict(set)
        self.memory_to_blocks: Dict[int, Set[int]] = defaultdict(set)  # NEW
    
    def index_memory(self, mem_id: int, block_indices: List[int]):
        for b in block_indices:
            self.block_to_memories[b].add(mem_id)
            self.memory_to_blocks[mem_id].add(b)  # NEW
    
    def update_from_query(self, memory_ids: List[int], scores: np.ndarray):
        for mem_id in memory_ids:
            # Fixed: use .get() to avoid defaultdict pollution
            for block_idx in self.memory_to_blocks.get(mem_id, ()):
                scores[block_idx] += self.learning_rate
```

### 3. Magic Numbers (from #103)

**Core need:** Understandable code

**Simplified approach:**
- One `nima_core/constants.py` file
- Only constants actually USED in multiple places
- NOT: extracting every number

```python
# nima_core/constants.py
"""NIMA Core Constants - defined once, used everywhere."""

# Memory scoring
DEFAULT_LEARNING_RATE = 0.1
MIN_MEMORY_AGE_HOURS = 3.0
MAX_MEMORY_AGE_DAYS = 30.0

# Affect dimensions  
AFFECT_DIMENSIONS = 7  # Panksepp's 7 primary affects

# Embeddings
DEFAULT_EMBEDDING_DIM = 1024
HYPERBOLIC_CURVATURE = 1.0
```

---

## Implementation Plan

### Phase 1: Quick Fixes (1 hour)
1. Fix #104's defaultdict bug
2. Create `constants.py` with 5-10 most-used values
3. Close #103 as "superseded by constants.py"

### Phase 2: Simplified Plugins (4 hours)
1. Single `NIMAPlugin` protocol
2. Simple `PluginRegistry` class
3. Only integrate scorers first (affect, embedder later)
4. No entry point discovery - explicit registration only

### Phase 3: Integration (2 hours)
1. Add scorer plugin hook to `TemporalDecay`
2. Add embedder plugin hook to `HyperbolicMemory`
3. Test with example plugins

---

## What NOT to Do (from PR #105 mistakes)

| PR #105 Did | Don't Do |
|-------------|-----------|
| 5 separate base classes | One Protocol |
| Dynamic lifecycle (load/unload) | Read-only after init |
| Entry point discovery | Explicit registration |
| Plugin metadata validation | Trust plugins |
| Graceful shutdown paths | Keep it simple |
| 24 files changed | <10 files |

---

## Files to Create/Modify

```text
nima_core/
  constants.py          # NEW - central constants
  plugin_registry.py    # NEW - simple registry
  plugins/
    __init__.py       # NEW - exports
    example.py         # NEW - example plugins
  storage/
    sparse_block_memory.py  # MODIFY - add reverse index (bugfix)
```

---

## Acceptance Criteria

- [ ] Reverse index works without defaultdict pollution
- [ ] Can register a custom scorer plugin
- [ ] Custom scorer affects memory recall
- [ ] Constants used in 3+ places are centralized
- [ ] Total new code <500 lines
- [ ] No runtime plugin discovery (v1)

---

*Created: 2026-03-13*
*Author: Lilu*
*Status: Draft for David review*
