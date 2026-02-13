# Migration Guide

If you were using a previous version of `nima-core` (internal or alpha), here is how to upgrade.

## 1. Import Paths Have Changed

**Old:**
```python
from nima_core.layers.affective_core import SubcorticalAffectiveCore
```

**New:**
```python
from nima_core import DynamicAffectSystem
```

The system has been flattened to make the Affect System the primary citizen.

## 2. Configuration Changes

The `baseline` parameter is now much more flexible.

**Old:**
```python
# Required a raw list
baseline = [0.5, 0.5, 0.5, 0.5, 0.5, 0.5, 0.5]
```

**New:**
```python
# Can use string aliases
baseline = "guardian"

# Or dictionaries
baseline = {"archetype": "guardian", "modifiers": {"PLAY": 0.1}}
```

## 3. OpenClaw Plugin Config

The plugin config schema has been simplified.

**Old `openclaw.json`:**
```json
"nima-affect": {
  "weights": [ ... ],
  "decay": 0.1
}
```

**New `openclaw.json`:**
```json
"nima-affect": {
  "identity_name": "MyBot",
  "baseline": "guardian"
}
```
(Decay and weights are now handled internally by the archetype system, though you can still override baseline with a raw array if needed).

## 4. State File Location

State files are now stored in `~/.nima/affect/` (or `$NIMA_HOME/affect/`) instead of scattered project directories.

- If you want to keep your old state, move your `affect_state_*.json` files to `~/.nima/affect/`.
