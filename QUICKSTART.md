# NIMA Core Quickstart

Install NIMA:

```bash
./install.sh
```

Add to `~/.openclaw/openclaw.json`:
```json
{
  "plugins": {
    "slots": {
      "memory": "nima-openclaw-plugin"
    },
    "entries": {
      "nima-openclaw-plugin": {
        "enabled": true,
        "identity_name": "your_bot",
        "baseline": "guardian"
      }
    }
  }
}
```

```bash
openclaw gateway restart
```

Verify unified DB is live:

```bash
sqlite3 ~/.nima/memory/nima.db "SELECT COUNT(*) FROM memory_nodes;"
./scripts/doctor.sh
```

Done. Your bot now has persistent memory on a unified `nima.db` (SQLite + sqlite-vec + GraphQLite).
