# NIMA Core Improvement Checklist

**Date:** 2026-02-13
**Status:** In Progress

## Phase 2: Affective Model Enhancements

### 2.1 Cross-Affect Interactions
- [x] Created `nima_core/cognition/affect_interactions.py`
- [x] Interaction matrix: FEAR suppresses PLAY, CARE suppresses RAGE, etc.
- [x] Threshold of 0.5 — only strong emotions affect others
- [x] Integrated into `process_input()` with `cross_affect` toggle
- [x] Synced to lilu_core

### 2.2 Intensity-Aware Decay
- [x] Updated `_apply_temporal_decay()` in dynamic_affect.py
- [x] Low intensity (< 0.3): faster decay (1.3x)
- [x] Moderate (0.3-0.6): normal decay
- [x] High intensity (> 0.6): slower decay (emotional hangover)
- [x] Synced to lilu_core

## Files to Update
1. `lilu_core/cognition/dynamic_affect.py`
2. `nima_core/nima_core/cognition/dynamic_affect.py`
3. `nima_core/nima_core/cognition/response_modulator_v2.py`
4. `nima_core/nima_core/cognition/archetypes.py`
5. `nima_core/openclaw_plugin/index.js`