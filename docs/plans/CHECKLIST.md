# NIMA Core Improvement Checklist

**Date:** 2026-02-13
**Status:** In Progress

## Phase 1: Critical Fixes

### 1.1 Momentum Parameter
- [x] Lilu Core: Already uses momentum correctly
- [x] NIMA Core: Fixed blend formula to use `(1 - momentum) * shift`
- [x] OpenClaw Plugin (JS): Fixed blendAffect to use momentum

### 1.2 Typo Fixes
- [x] Checked both packages — no typos found (code is clean)

### 1.3 Exception Hierarchy
- [x] Created `nima_core/cognition/exceptions.py`
- [x] Added custom exceptions: NimaError, AffectVectorError, InvalidAffectNameError, etc.
- [x] Updated `__init__.py` to export exceptions

### 1.4 Input Validation
- [x] Added `_validate_affect_dict()` - validates affect names and values
- [x] Added `_validate_intensity()` - validates intensity range
- [x] Both called at start of `process_input()`
- [x] All tests passing

## Files to Update
1. `lilu_core/cognition/dynamic_affect.py`
2. `nima_core/nima_core/cognition/dynamic_affect.py`
3. `nima_core/nima_core/cognition/response_modulator_v2.py`
4. `nima_core/nima_core/cognition/archetypes.py`
5. `nima_core/openclaw_plugin/index.js`