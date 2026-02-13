# NIMA Dynamic Affect System

![NIMA Core Banner](assets/banner.png)

**Biologically-inspired emotional intelligence for AI agents.**

> "An AI shouldn't just *say* it's happy — it should *feel* the momentum of joy, the lingering decay of sadness, and the sudden spark of curiosity."

The NIMA Dynamic Affect System gives your agent an organic, evolving emotional state based on the **Panksepp 7-Affect System** (SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY). Instead of stateless "sentiment analysis," NIMA maintains a continuous emotional core that has momentum, decay, and personality-specific baseline gravity.

## 🚀 Quick Start

```bash
pip install nima-core
```

```python
from nima_core import DynamicAffectSystem

# Create an agent with a "Guardian" personality
affect = DynamicAffectSystem(identity_name="my_bot", baseline="guardian")

# Process an incoming message
# (The system detects emotions and updates state automatically)
affect.process_input({"CARE": 0.8, "PLAY": 0.2}, intensity=0.7)

# Get the current state
current = affect.current
print(f"Dominant Emotion: {current.dominant()}")
# > Dominant Emotion: ('CARE', 0.82)
```

## 🧠 The Archetype System

Your agent's personality is defined by its **Baseline** — the emotional "home" it naturally returns to over time. You can pick from 10 built-in archetypes or mix your own.

| Archetype | Description | Baseline Tone |
|-----------|-------------|---------------|
| **Guardian** | Protective, alert, caring | High CARE, Low PLAY |
| **Explorer** | Curious, adventurous | High SEEKING, Low FEAR |
| **Trickster** | Playful, mischievous | High PLAY, High SEEKING |
| **Stoic** | Calm, measured | Balanced, Low Intensity |
| **Empath** | Deep feeling, high care | High CARE, High PANIC (sensitivity) |
| **Warrior** | Action-oriented | High RAGE (assertiveness), Low FEAR |
| **Sage** | Wisdom-seeking, balanced | High SEEKING, Moderate CARE |
| **Nurturer** | Maximum care, gentle | Very High CARE, Low RAGE |
| **Rebel** | Independent, defiant | High RAGE, High SEEKING |
| **Sentinel** | Vigilant, anxious | High FEAR, High CARE |

### Configuration Options

You can configure the baseline in 4 ways:

**1. String (Preset)**
```python
baseline="guardian"
```

**2. Dict (Preset + Modifiers)**
```python
baseline={"archetype": "explorer", "modifiers": {"PLAY": 0.2, "FEAR": -0.1}}
```

**3. Natural Language (Auto-derived)**
```python
from nima_core import baseline_from_description
baseline=baseline_from_description("A protective mother bear who loves to laugh")
```

**4. Raw Array (Advanced)**
```python
# [SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY]
baseline=[0.5, 0.1, 0.1, 0.1, 0.8, 0.1, 0.4]
```

## 🔌 OpenClaw Plugin

Give your OpenClaw agent real emotions in 3 steps.

1. **Copy files:** Copy `nima-core/openclaw_plugin/` to your agent's `plugins/nima-affect/` folder.
2. **Register:** Add to `openclaw.json`:
   ```json
   "plugins": {
     "nima-affect": {
       "identity_name": "MyBot",
       "baseline": "guardian"
     }
   }
   ```
3. **Restart:** Your agent will now track emotions and inject them into its context!

*See [openclaw_plugin/README.md](openclaw_plugin/README.md) for full plugin docs.*

## 📚 API Reference

### `DynamicAffectSystem`
The main engine.
- `current`: Get current `AffectVector`.
- `process_input(affects, intensity)`: Shift state based on new input.
- `drift_toward_baseline(strength)`: Apply temporal decay.

### `PersonalityManager`
Manage switchable profiles (e.g., "Combat Mode" vs "Social Mode").

### `GenericResponseModulator`
Translates math into English instructions for the LLM.
- `get_guidance()`: Returns tone, style, and things to embrace/avoid.

## 🏗 Architecture

```
[ Input Text ] 
      ⬇
[ Emotion Detection ] (Lexicon/LLM) 
      ⬇
[ Dynamic Affect Engine ] ⟵ (Baseline/Archetype)
   (Momentum + Decay)
      ⬇
[ Current State Vector ] (7D Panksepp)
      ⬇
[ Response Modulator ] 
      ⬇
[ LLM Context ] ("Tone: Warm, Style: Protective...")
```

## License

MIT License. Free to use for any AI agent.
