# Temporal Narrative Synthesis — Specification

**Version:** 1.0  
**Module:** `nima_core/dream/temporal_narrative.py`  
**Author:** Lilu / nima-core  
**Last updated:** 2026-04-11

---

## Overview

The Temporal Narrative Synthesizer is NIMA's **Story Engine** — its ability to weave isolated memory fragments into a coherent narrative that unfolds across time. It is not a retrieval system (finding facts) but a **synthesis system** (telling stories from facts).

Memory fragments are timestamped moments. The synthesizer:
1. **Reconstructs a timeline** — orders memories chronologically
2. **Detects the arc type** — growth, struggle, exploration, relationship, identity
3. **Generates narrative text** — weaves beats into a coherent paragraph

The synthesizer is LLM-powered (kimi/kimi-code via Ollama) with a deterministic fallback when the LLM is unavailable.

---

## Brain Lobe Terminology

The system uses brain anatomy metaphors for memory organization:

| Brain Region | NIMA Term | Purpose | NIMA Field |
|---|---|---|---|
| **Frontal Lobe** | `lobe` | Executive, planning, foresight | `lobe` |
| **Temporal Lobe** | `region` | Memory, emotion, auditory | `region` |
| **Parietal Lobe** | `cortex` | Spatial, integration, cross-domain | `cortex` |

### Lobe Mapping

```python
LOBE_MAP = {
    "planning": "lobe",
    "foresight": "lobe",
    "executive": "lobe",
    "memory": "region",
    "emotion": "region",
    "emotional": "region",
    "temporal": "region",
    "spatial": "cortex",
    "integration": "cortex",
    "cross_domain": "cortex",
    "synthesis": "cortex",
}
```

The `lobe()` helper maps a domain keyword to its lobe:

```python
lobe("faith planning")       # → "lobe"
lobe("emotional memory")     # → "region"
lobe("cross-domain synthesis") # → "cortex"
```

---

## Core Dataclasses

### NarrativeBeat

A single beat in a narrative — one moment in time.

```python
@dataclass
class NarrativeBeat:
    timestamp: datetime      # When this memory occurred
    memory_id: int           # Reference to the memory node
    summary: str             # Memory text (truncated to 300 chars)
    emotion: Optional[str]    # Dominant emotion (e.g., "joy", "frustration")
    domains: List[str]       # Semantic domains (e.g., ["faith", "family"])
    lobe: str                 # Brain lobe signature ("lobe", "region", "cortex")
```

### NarrativeArc

A coherent narrative arc across time.

```python
@dataclass
class NarrativeArc:
    beats: List[NarrativeBeat]      # Ordered list of narrative beats
    arc_type: str                   # "growth" | "struggle" | "exploration" | "relationship" | "identity"
    duration_days: int              # Days between first and last beat
    dominant_emotion: str           # Most common emotion across beats
    key_insight: str                # Generated narrative text
    lobe_signature: str             # Combined lobe signature (e.g., "wing_hall")
```

---

## API Reference

### TemporalNarrativeSynthesizer

```python
from nima_core.dream.temporal_narrative import TemporalNarrativeSynthesizer

synth = TemporalNarrativeSynthesizer(
    db_path=None,       # Optional; defaults to NIMA_DB_PATH from config
    min_beats=3,        # Minimum memories required for synthesis
    max_beats=50,       # Maximum beats to include
)
```

#### synthesize()

```python
arc = synth.synthesize(
    memories,           # List[Dict] with 'text'/'summary', 'created_at', 'domains'
    topic=None,         # Optional arc type hint (e.g., "faith", "family")
    force=False,        # Force synthesis even if below min_beats
) -> NarrativeArc
```

**Returns:** A `NarrativeArc` with all beats ordered chronologically and narrative text generated.

**Raises:** Returns an empty arc (`arc_type="insufficient_data"`) if fewer than `min_beats` memories are available and `force=False`.

#### format_for_context()

```python
context_str = synth.format_for_context(arc) -> str
```

Formats a `NarrativeArc` as a readable string suitable for injection into a prompt context window:

```
[NARRATIVE ARC — GROWTH | wing_room]
  Duration: 45 days | Emotion: determination
  Key Insight: Over the past six weeks, User's approach to...
  Beats:
    [2026-02-15] Started exploring auth migration...
    [2026-02-28] First successful deployment of the...
    [2026-03-10] Refactored the entire pipeline based on...
  ... and 5 more beats
```

### Convenience Function

```python
from nima_core.dream.temporal_narrative import synthesize_temporal_narrative

narrative_text = synthesize_temporal_narrative(
    memories,    # List[Dict]
    topic=None,  # Optional topic hint
) -> str        # Returns narrative string directly
```

---

## Usage Examples

### Basic Synthesis

```python
from nima_core.dream.temporal_narrative import TemporalNarrativeSynthesizer

synth = TemporalNarrativeSynthesizer()

# Fetch memories from NIMA DB
memories = [
    {"id": 1, "text": "Started working on the auth migration today", "created_at": "2026-03-01T10:00:00Z", "domains": ["engineering"]},
    {"id": 2, "text": "First test passed for the JWT refresh flow", "created_at": "2026-03-05T14:30:00Z", "domains": ["engineering"]},
    {"id": 3, "text": "Deployed auth-migration to production", "created_at": "2026-03-10T16:00:00Z", "domains": ["engineering"]},
]

arc = synth.synthesize(memories)
print(arc.key_insight)
# → "Over the course of nine days in early March, User's auth migration..."
print(arc.arc_type)      # → "growth"
print(arc.lobe_signature)  # → "region" (domains resolved to temporal lobe)
```

### With Topic Hint

```python
# Force the arc type — useful when you know the theme
arc = synth.synthesize(memories, topic="faith")
print(arc.arc_type)  # → "faith" (even if keyword detection would pick something else)
```

### In Dream Consolidation

The synthesizer is wired into NIMA's dream consolidation pipeline. Every night, the Dream Engine:

1. Collects recent memories (last 24h or since last run)
2. Groups them by topic/domain
3. Calls `TemporalNarrativeSynthesizer.synthesize()` for each group
4. Stores the resulting narrative arcs back into memory as `hall_discoveries`

```python
# Inside DreamConsolidator
from nima_core.dream.temporal_narrative import TemporalNarrativeSynthesizer

synth = TemporalNarrativeSynthesizer()

for topic, memories in grouped_memories.items():
    arc = synth.synthesize(memories, topic=topic)
    if arc.beats:
        # Store as a new synthesized memory
        store_narrative_memory(arc)
```

### Injecting Narrative into Context

```python
arc = synth.synthesize(memories)
context = synth.format_for_context(arc)

# Use in a prompt
prompt = f"{context}\n\nBased on this narrative, what should Nova focus on next?"
```

---

## Arc Type Detection

Arc types are detected via keyword analysis of the beat summaries:

| Arc Type | Keywords |
|---|---|
| **growth** | grow, learn, develop, improve, progress, build, achieve, first time |
| **struggle** | frustrat, stuck, hard, difficult, fail, struggle, stress, anxiety |
| **exploration** | discover, explore, try, experiment, wonder, curious |
| **relationship** | wife, partner, kids, family, friend, together, love, marriage |
| **identity** | (default fallback) |

The `detect_arc_type()` function counts keyword occurrences and returns the dominant type.

---

## LLM Narrative Generation

The narrative text is generated by calling `llm_complete()` with a structured prompt:

```
You are NIMA's temporal narrative synthesizer.
Given N memory fragments in chronological order, weave them into a coherent narrative arc about {arc_type}.

Memory fragments:
1. [2026-03-01] Started working on the auth migration...
2. [2026-03-05] First test passed for the JWT refresh...
...

Output a single narrative paragraph (100-200 words) that:
- Follows chronological order
- Shows how events connect over time
- Captures emotional texture
- Uses specific memory details
- Names the key insight or turning point
Output ONLY the narrative — no preamble, no commentary.
```

**Fallback:** If the LLM call fails, a deterministic template generates a minimal narrative using beat metadata (dates, emotion, count).

---

## Dream Engine Integration

The Temporal Narrative Synthesizer is part of the **Dream Engine** — NIMA's nightly consolidation system. It runs after:

1. Memory ingestion (Phase 3)
2. Pattern detection
3. NER enrichment

The synthesizer receives the output of pattern detection (grouped memories by topic) and produces narrative arcs that are then stored as high-level `hall_discoveries` memories.

```
Dream Consolidation Flow:
  ingest() → pattern_detect() → synthesize_narratives() → store_arcs()
                                              ↑
                                   TemporalNarrativeSynthesizer.synthesize()
```

The `synthesize_narrative` step is the **Story Engine** in NIMA's cognitive architecture. It transforms raw episodic memories into **semantic narrative knowledge** — the kind of understanding that enables NIMA to say "User has been working on auth for three weeks and is finally seeing progress" rather than just listing isolated facts.

---

## Schema

The synthesizer works with standard NIMA memory dicts:

```python
{
    "id": int,
    "text": str,              # or "summary"
    "created_at": str | int | float,  # ISO-8601 or Unix timestamp
    "domains": List[str],     # optional semantic domains
    "emotion": str,           # optional dominant emotion
    "dominant_emotion": str,  # optional (alternative field name)
}
```

All fields beyond `id` and `text`/`created_at` are optional — the synthesizer will fall back to defaults.

---

## Limitations

1. **Minimum beat count** — Synthesis is skipped if fewer than `min_beats` (default: 3) memories are available. Use `force=True` to override.
2. **No cross-lobe synthesis optimization** — Memories with different lobe signatures are currently synthesized together. Future work could route different lobes to different synthesis strategies.
3. **LLM dependency** — Narrative quality depends on the LLM. Deterministic fallback is functional but less rich.
4. **No entity tracking across beats** — The synthesizer does not currently track how specific entities (e.g., "User", "Partner") evolve across the narrative arc. This is a planned enhancement.

---

## References

- Module: `nima_core/dream/temporal_narrative.py`
- Related: [NIMA_2_SPEC.md](./NIMA_2_SPEC.md) — Dream Engine architecture
- Related: [AFFECTIVE_NEXT_GEN.md](./AFFECTIVE_NEXT_GEN.md) — Emotional tagging integration

---

*Document version: 1.0*  
*Last updated: 2026-04-11*
