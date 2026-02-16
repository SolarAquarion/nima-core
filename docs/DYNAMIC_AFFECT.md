# Dynamic Affect System

NIMA's emotional intelligence layer based on Jaak Panksepp's 7 primary affects.

## Overview

The dynamic affect system tracks emotional state across conversations, providing context-aware responses and memory tagging.

## The 7 Primary Affects (Panksepp)

1. **SEEKING** - Curiosity, exploration, anticipation
2. **RAGE** - Anger, frustration, righteous indignation
3. **FEAR** - Anxiety, worry, threat response
4. **LUST** - Desire, passion, creative energy
5. **CARE** - Nurturing, compassion, protective instinct
6. **PANIC** - Separation distress, loneliness, grief
7. **PLAY** - Joy, humor, spontaneity

## Configuration

Enable via OpenClaw plugin config:

```json
{
  "plugins": {
    "entries": {
      "nima-affect": {
        "enabled": true,
        "baseline": "Guardian",  // or array [SEEK, RAGE, FEAR, LUST, CARE, PANIC, PLAY]
        "skipSubagents": false
      }
    }
  }
}
```

### Baseline Options

**Archetype name (string):**
- "Guardian", "Scholar", "Creator", "Warrior", "Healer", "Explorer", "Sage", "Maverick", "Builder", "Empath"

**7-value array:**
```json
"baseline": [0.6, 0.2, 0.2, 0.3, 0.5, 0.2, 0.4]
```

**Object with modifiers:**
```json
"baseline": {
  "archetype": "Guardian",
  "modifiers": {
    "SEEKING": 0.1,
    "CARE": 0.2
  }
}
```

See [AFFECTIVE_CORE_PROFILES_GUIDE.md](./AFFECTIVE_CORE_PROFILES_GUIDE.md) for all archetypes.

## How It Works

1. **Message Analysis** - Extracts emotional content from user input
2. **State Update** - Adjusts affect levels based on:
   - Message content (lexicon-based detection)
   - Emoji signals
   - Contextual patterns (caps, punctuation)
3. **Memory Tagging** - Stores affect state with each memory
4. **Response Hints** - Influences agent tone and priorities

## Affect State Format

```json
{
  "SEEKING": 0.65,
  "RAGE": 0.15,
  "FEAR": 0.20,
  "LUST": 0.30,
  "CARE": 0.55,
  "PANIC": 0.10,
  "PLAY": 0.45
}
```

## Integration Points

- **Memory capture** - Every turn tagged with affect state
- **Recall** - Can filter/rank by emotional similarity
- **Response** - Context injection adjusts agent behavior
- **NIMA consolidation** - Emotional patterns extracted during dream phase

## Disable

Set `enabled: false` or remove from plugin entries.

## See Also

- [AFFECTIVE_CORE_PROFILES_GUIDE.md](./AFFECTIVE_CORE_PROFILES_GUIDE.md) - All personality archetypes
- [nima-affect plugin](../openclaw_hooks/nima-affect/) - Implementation
