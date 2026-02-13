# NIMA Core Improvement Checklist

**Date:** 2026-02-13
**Status:** In Progress

## Phase 1: Critical Fixes

### 1.1 Momentum Parameter
- [x] Lilu Core: Already uses momentum correctly
- [x] NIMA Core: Fixed blend formula to use `(1 - momentum) * shift`
- [x] OpenClaw Plugin (JS): Fixed blendAffect to use momentum

### 1.2 Typo Fixes
Need to verify both files for typos mentioned in plan.

### 1.3 Exception Hierarchy
- [ ] Create `nima_core/cognition/exceptions.py`
- [ ] Add custom exceptions: NimaError, AffectVectorError, etc.

### 1.4 Input Validation
- [ ] Add `_validate_affect_dict()` 
- [ ] Add `_validate_baseline()`

## Files to Update
1. `lilu_core/cognition/dynamic_affect.py`
2. `nima_core/nima_core/cognition/dynamic_affect.py`
3. `nima_core/nima_core/cognition/response_modulator_v2.py`
4. `nima_core/nima_core/cognition/archetypes.py`
5. `nima_core/openclaw_plugin/index.js`