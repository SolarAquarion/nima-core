# Fixes & Improvements

## Feb 13, 2026

### 🧹 Code Cleanup & Audit
- **Removed Hardcoded Identity:** Eliminated all references to specific users ("Lilu", "David") or paths ("/Users/lilu"). The system is now fully generic.
- **Dead Code Removal:** Deleted unused experimental engines (Courage, Daring, Mastery, Nurturing) to focus purely on the core Dynamic Affect System.
- **Dependency Clean:** Removed heavy ML dependencies from the core path.

### 🚀 New Features
- **Archetype System:** Added 10 built-in personality archetypes (Guardian, Explorer, Trickster, etc.) to make setup instant.
- **Natural Language Baselines:** You can now set a baseline with a string description like "A grumpy warrior".
- **JS/Python Parity:** Ensured the OpenClaw plugin (JS) and Core (Python) use identical math for momentum and decay.
- **Atomic Persistence:** State saves are now atomic to prevent corruption in multi-agent environments.

### 📚 Documentation
- **New Setup Guide:** Step-by-step instructions for any AI agent.
- **Plugin Docs:** Complete reference for OpenClaw integration.
- **Technical Deep Dive:** Documented the math behind the affect vectors.

### 🐛 Bug Fixes
- Fixed "source" field missing in some state saves.
- Fixed timestamp precision issues in decay calculation.
- Standardized the Panksepp order across all modules: `[SEEKING, RAGE, FEAR, LUST, CARE, PANIC, PLAY]`.
