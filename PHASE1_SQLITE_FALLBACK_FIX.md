# Phase 1: SQLite Fallback Implementation
**Priority:** P0 URGENT - Data Loss Prevention  
**Status:** In Progress

## Current Vulnerability

**File:** `openclaw_hooks/nima-memory/index.js`  
**Function:** `storeMemory()` (line 689)  
**Issue:** Database write failures result in permanent memory loss

```javascript
// Line 800-802 - CURRENT CODE (BROKEN)
} catch (err) {
    console.error(`[nima-memory] Store failed: ${err.message}`);
    return false;  // ❌ Memory lost - no fallback!
}
```

## Fix Strategy

### 1. Add Emergency Backup Directory

Create fallback storage for when all database writes fail:

```javascript
const EMERGENCY_DIR = join(MEMORY_DIR, "emergency_backups");

// In initDatabase():
if (!existsSync(EMERGENCY_DIR)) {
  mkdirSync(EMERGENCY_DIR, { recursive: true });
}
```

### 2. Modify storeMemory() Error Handling

**Replace lines 800-806 with:**

```javascript
} catch (err) {
    console.error(`[nima-memory] Primary storage failed: ${err.message}`);
    
    // FALLBACK 1: Try writing to emergency backup file
    try {
      const backupFile = join(EMERGENCY_DIR, `backup_${Date.now()}_${randomBytes(4).toString("hex")}.json`);
      writeFileSync(backupFile, JSON.stringify(data, null, 2), "utf-8");
      console.warn(`[nima-memory] ⚠️ Saved to emergency backup: ${backupFile}`);
      console.warn(`[nima-memory] ⚠️ RUN RECOVERY: python3 scripts/recover_backups.py`);
      return false; // Still mark as failed, but data is saved
    } catch (backupErr) {
      console.error(`[nima-memory] ❌ CRITICAL: Emergency backup ALSO failed!`);
      console.error(`[nima-memory] Lost memory: ${JSON.stringify(data.input.summary)}`);
      return false;
    }
  } finally {
    // Clean up temp file (existing code stays)
    try {
      if (existsSync(tempFile)) {
        unlinkSync(tempFile);
      }
    } catch (cleanupErr) {
      // Ignore cleanup errors
    }
  }
```

### 3. Create Recovery Script

**New file:** `scripts/recover_backups.py`

```python
#!/usr/bin/env python3
"""
Recover Emergency Backups
==========================
Import emergency backup JSON files into SQLite database.

Usage:
    python3 scripts/recover_backups.py
    python3 scripts/recover_backups.py --dry-run
"""

import sqlite3
import json
import os
from pathlib import Path
from datetime import datetime

MEMORY_DIR = Path.home() / ".nima" / "memory"
EMERGENCY_DIR = MEMORY_DIR / "emergency_backups"
GRAPH_DB = MEMORY_DIR / "graph.sqlite"

def recover_backups(dry_run=False):
    """Import all emergency backup files into SQLite."""
    if not EMERGENCY_DIR.exists():
        print("✓ No emergency backups directory found")
        return
    
    backup_files = list(EMERGENCY_DIR.glob("backup_*.json"))
    
    if not backup_files:
        print("✓ No emergency backups to recover")
        return
    
    print(f"Found {len(backup_files)} emergency backup(s)")
    
    if dry_run:
        print("\n🔍 DRY RUN - would recover:")
        for f in backup_files:
            data = json.loads(f.read_text())
            ts = datetime.fromtimestamp(data['timestamp']).strftime("%Y-%m-%d %H:%M:%S")
            print(f"  - {f.name}: {ts} - {data['input']['who']} → {data['output']['summary'][:60]}")
        return
    
    # Connect to database
    db = sqlite3.connect(str(GRAPH_DB))
    db.execute("PRAGMA journal_mode=WAL")
    
    recovered = 0
    failed = []
    
    for backup_file in backup_files:
        try:
            data = json.load(open(backup_file))
            
            # Start transaction
            db.execute("BEGIN TRANSACTION")
            
            # Insert nodes (same logic as storeMemory)
            cur = db.execute(
                "INSERT INTO memory_nodes (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) VALUES (?, 'input', ?, ?, ?, ?, ?, ?, ?, ?)",
                (data['timestamp'], data['input']['text'], data['input']['summary'], data['input']['who'],
                 data['affect_json'], data['session_key'], data['conversation_id'], data['turn_id'], data.get('fe_score', 0.5))
            )
            input_id = cur.lastrowid
            
            cur = db.execute(
                "INSERT INTO memory_nodes (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) VALUES (?, 'contemplation', ?, ?, 'self', ?, ?, ?, ?, ?)",
                (data['timestamp'], data['contemplation']['text'], data['contemplation']['summary'],
                 data['affect_json'], data['session_key'], data['conversation_id'], data['turn_id'], data.get('fe_score', 0.5))
            )
            contemp_id = cur.lastrowid
            
            cur = db.execute(
                "INSERT INTO memory_nodes (timestamp, layer, text, summary, who, affect_json, session_key, conversation_id, turn_id, fe_score) VALUES (?, 'output', ?, ?, 'self', ?, ?, ?, ?, ?)",
                (data['timestamp'], data['output']['text'], data['output']['summary'],
                 data['affect_json'], data['session_key'], data['conversation_id'], data['turn_id'], data.get('fe_score', 0.5))
            )
            output_id = cur.lastrowid
            
            # Create edges
            db.execute("INSERT INTO memory_edges (source_id, target_id, relation, weight) VALUES (?, ?, 'triggered', 1.0)", (input_id, contemp_id))
            db.execute("INSERT INTO memory_edges (source_id, target_id, relation, weight) VALUES (?, ?, 'produced', 1.0)", (contemp_id, output_id))
            db.execute("INSERT INTO memory_edges (source_id, target_id, relation, weight) VALUES (?, ?, 'responded_to', 1.0)", (output_id, input_id))
            
            # Create turn
            db.execute(
                "INSERT INTO memory_turns (turn_id, input_node_id, contemplation_node_id, output_node_id, timestamp, affect_json) VALUES (?, ?, ?, ?, ?, ?)",
                (data['turn_id'], input_id, contemp_id, output_id, data['timestamp'], data['affect_json'])
            )
            
            db.commit()
            
            # Archive the backup file
            archive_dir = EMERGENCY_DIR / "recovered"
            archive_dir.mkdir(exist_ok=True)
            backup_file.rename(archive_dir / backup_file.name)
            
            recovered += 1
            print(f"✓ Recovered: {backup_file.name}")
            
        except Exception as e:
            db.rollback()
            failed.append((backup_file.name, str(e)))
            print(f"✗ Failed: {backup_file.name} - {e}")
    
    db.close()
    
    print(f"\n{'='*60}")
    print(f"✓ Recovered: {recovered} memories")
    if failed:
        print(f"✗ Failed: {len(failed)} backups")
        for name, err in failed:
            print(f"  - {name}: {err}")
    print(f"{'='*60}")

if __name__ == "__main__":
    import sys
    dry_run = "--dry-run" in sys.argv
    recover_backups(dry_run)
```

## Testing Plan

### Test 1: Simulate Database Failure

```bash
# Make database read-only to force write failure
chmod 444 ~/.nima/memory/graph.sqlite

# Trigger a memory capture (send message to agent)
# Expected: Emergency backup created in emergency_backups/

# Verify backup exists
ls -lh ~/.nima/memory/emergency_backups/

# Restore permissions
chmod 644 ~/.nima/memory/graph.sqlite
```

### Test 2: Recover Backups

```bash
# Dry run first
python3 scripts/recover_backups.py --dry-run

# Actually recover
python3 scripts/recover_backups.py

# Verify recovery
sqlite3 ~/.nima/memory/graph.sqlite "SELECT COUNT(*) FROM memory_nodes"
```

### Test 3: Emergency Backup Failure

```bash
# Make entire memory directory read-only
chmod 444 ~/.nima/memory/

# Trigger capture
# Expected: Console errors logged, but no crash

# Restore
chmod 755 ~/.nima/memory/
```

## Implementation Checklist

- [ ] Add `EMERGENCY_DIR` constant
- [ ] Create emergency directory in `initDatabase()`
- [ ] Modify `storeMemory()` catch block with fallback
- [ ] Create `scripts/recover_backups.py`
- [ ] Add test cases to `tests/test_fallback.py`
- [ ] Update README with recovery instructions
- [ ] Test all 3 scenarios above
- [ ] Commit changes
- [ ] Update SKILL.md changelog

## Success Criteria

- ✅ Database write failures no longer lose data
- ✅ Emergency backups created on failure
- ✅ Recovery script imports backups successfully
- ✅ Console warnings alert operator to run recovery
- ✅ Total failure (both DB + backup) logs error but doesn't crash

## Estimated Time

2-3 hours (implementation + testing + documentation)
