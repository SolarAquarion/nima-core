# NIMA Archetypes Guide

## Overview

NIMA uses **affective archetypes** — personality blueprints based on Panksepp's 7 primary affects.

## The 7 Core Affects

| Affect | Description |
|--------|-------------|
| **SEEKING** | Curiosity, exploration |
| **RAGE** | Assertion, boundaries |
| **FEAR** | Caution, safety |
| **LUST** | Social bonding |
| **CARE** | Nurturing, support |
| **PANIC/GRIEF** | Connection, longing |
| **PLAY** | Joy, engagement |

## Built-in Archetypes

```python
from nima_core import get_archetype

guardian = get_archetype("guardian")
```

Available: guardian, explorer, trickster, stoic, empath, warrior, sage, nurturer, rebel, sentinel

| Archetype | Description |
|-----------|-------------|
| **guardian** | Protective, alert, caring |
| **explorer** | Curious, adventurous |
| **trickster** | Playful, mischievous |
| **stoic** | Calm, measured |
| **empath** | Deep feeling, high care |
| **warrior** | Action-oriented, higher rage tolerance |
| **sage** | Wisdom-seeking, balanced |
| **nurturer** | Maximum care, gentle |
| **rebel** | Independent, defiant |
| **sentinel** | Vigilant, watchful, anxious |

---

*Part of the Noosphere Integrated Memory Architecture*
