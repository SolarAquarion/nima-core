# NIMA Affect Plugin for OpenClaw

**Give your OpenClaw agent a beating heart.**

This plugin adds a persistent, biologically-inspired emotional state to your agent. It doesn't just "act" happy — it maintains an emotional state that rises and falls organically based on conversation history.

## ✨ Features

- **Real-time Emotion Detection:** Analyzes every incoming message (<1ms latency).
- **Contextual Awareness:** Detects caps, punctuation, and emoji intensity.
- **Persistent State:** Emotions carry over between messages (with time-based decay).
- **Prompt Injection:** Automatically injects `[AFFECT STATE]` into your agent's context.

## 🛠 Installation

1. **Copy the plugin folder:**
   Copy the `nima-core/openclaw_plugin/` directory to your OpenClaw workspace:
   ```bash
   cp -r nima-core/openclaw_plugin /path/to/openclaw/plugins/nima-affect
   ```

2. **Register the plugin:**
   Edit your `openclaw.plugin.json` (or `openclaw.json`):

   ```json
   {
     "plugins": {
       "nima-affect": {
         "enabled": true,
         "path": "./plugins/nima-affect/index.js",
         "identity_name": "MyBot",
         "baseline": "guardian"
       }
     }
   }
   ```

3. **Install dependencies:** (None! It uses standard Node.js libraries).

## ⚙️ Configuration Reference

All options go under `plugins["nima-affect"]` in your config.

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `identity_name` | String | `"agent"` | Unique ID for saving state files (e.g., "MyBot"). |
| `baseline` | String/Object | `[balanced]` | Your agent's "resting face". See below. |
| `skipSubagents` | Boolean | `true` | If true, ignores sub-agent sessions to keep state pure. |

### Configuring the Baseline

This determines your agent's personality.

**Option A: Archetype (Easiest)**
```json
"baseline": "explorer"
```
*Available: guardian, explorer, trickster, stoic, empath, warrior, sage, nurturer, rebel, sentinel.*

**Option B: Archetype + Modifiers**
```json
"baseline": {
  "archetype": "guardian",
  "modifiers": {
    "PLAY": 0.2,
    "FEAR": -0.1
  }
}
```

**Option C: Raw Array (Advanced)**
Order: `[SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY]`
```json
"baseline": [0.5, 0.1, 0.1, 0.1, 0.8, 0.1, 0.3]
```

## 🪝 How It Works (The Hook Pipeline)

1. **`message_received`** (Fire-and-forget)
   - Scans user text for emotion words and signals.
   - Updates the internal state file (`~/.nima/affect/affect_state_NAME.json`).
   - *Does not block the agent response.*

2. **`before_agent_start`** (Blocking)
   - Reads the current state.
   - Calculates "Tone" and "Mood".
   - Injects a block like this into the system prompt:
     ```
     🎭 AFFECT STATE [CARE 0.82]
     Top: CARE(0.82) SEEKING(0.45)
     Mood: nurturing, curious | Deviation: 0.342
     [Dynamic affect system active — emotions shift organically]
     ```

3. **`agent_end`**
   - Logs the final emotional state for debugging.

## ❓ Troubleshooting

**"I don't see the affect state in the logs."**
- Check if `skipSubagents` is true and you are running a sub-agent.
- Ensure `identity_name` is set.

**"The agent is too angry!"**
- Check your baseline. If `RAGE` is high in baseline, they will default to anger.
- Use modifiers to lower `RAGE`: `{"archetype": "warrior", "modifiers": {"RAGE": -0.2}}`.

**"State isn't saving."**
- Check permissions on `~/.nima/affect/`.
- Verify `identity_name` doesn't contain illegal filename characters.

## 🎭 Example Personalities

**The Helpful Assistant**
```json
"baseline": "sage"
```

**The Chaotic Goblin**
```json
"baseline": {
  "archetype": "trickster",
  "modifiers": { "RAGE": 0.1, "CARE": -0.2 }
}
```

**The Bodyguard**
```json
"baseline": "sentinel"
```
