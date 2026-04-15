# NIMA DB Health Runbook

This runbook walks through diagnosing and repairing a corrupt or
degraded NIMA unified SQLite database.

## Symptoms

| Symptom | Likely cause | First check |
|---|---|---|
| `retrieve()` p50 > 200 ms | DB corruption OR cold vec0 | `nima_db_integrity_status` in `/federation/metrics` |
| Keyword signal returns 0 hits every query | FTS5 shadow tables damaged | `run_integrity_check` or `PRAGMA integrity_check` on the DB |
| Logs show `database disk image is malformed` | B-tree corruption | immediate repair |
| `nima_db_integrity_status` gauge reports `-1` | corruption flag set at runtime | repair script |
| `nima_signal_orphaned_total{signal=keyword}` grows | FTS5 query exceeds tail budget every call | usually a symptom of corruption; run diagnosis |
| DB file much larger than `30k rows * ~10 KB ~= 300 MB` | orphaned / unreclaimed pages | `VACUUM` (the repair script does this) |

## Diagnosis (safe, read-only)

```bash
# Integrity check — ~100x slower than quick_check, more verbose
sqlite3 ~/.nima/memory/nima.db "PRAGMA integrity_check" | head -30

# Fast integrity probe — sub-100ms on 30k rows
sqlite3 ~/.nima/memory/nima.db "PRAGMA quick_check"

# File sanity
ls -la ~/.nima/memory/nima.db*
du -sh ~/.nima/memory/nima.db
```

A healthy 30 k-row NIMA DB is typically under 200 MB. **>500 MB with
30 k rows almost always means orphaned pages.**

## Watching health live

```bash
# Poll the gauge every 5 seconds
watch -n 5 'curl -s http://localhost:PORT/federation/metrics | jq .nima_db_integrity_label'
```

The background `DBHealthMonitor` also re-checks every 5 minutes by
default and logs at ERROR level whenever `quick_check` fails.

## Repair (destructive — always back up first)

```bash
# 1. Backup with fsync + sha256 verification
python3 scripts/ops/backup_nima_db.py
# -> OK: backed up ~/.nima/memory/nima.db -> ~/.nima/backups/nima.db.backup.<ts>

# 2. Dry-run repair (read-only — reports what would happen)
python3 scripts/ops/repair_nima_db.py --dry-run

# 3. Execute repair to a side-car file (live DB untouched)
python3 scripts/ops/repair_nima_db.py --execute
# -> OK: repaired copy at ~/.nima/memory/nima.db.repaired

# 4. Inspect the repaired file independently
sqlite3 ~/.nima/memory/nima.db.repaired "PRAGMA integrity_check" | head -5
sqlite3 ~/.nima/memory/nima.db.repaired "SELECT COUNT(*) FROM memory_nodes"

# 5. Stop the API (use SIGTERM, NEVER kill -9)
#    e.g. launchctl stop nima-api, systemctl stop nima-api, etc.

# 6. Atomic swap
STAMP=$(date +%Y%m%d%H%M%S)
mv ~/.nima/memory/nima.db ~/.nima/memory/nima.db.bad.$STAMP
mv ~/.nima/memory/nima.db.repaired ~/.nima/memory/nima.db

# 7. Restart the API and verify
python3 scripts/ops/bench_retrieve.py
curl -s http://localhost:PORT/federation/metrics | jq .nima_db_integrity_label
# Expect: "ok" and retrieve p50 well under 100 ms
```

## Prevention

The following are load-bearing — violating any one of them is how NIMA
DBs go bad:

- **All writes go through `with_writer_lock()` from
  `nima_core.storage.db_health`.** Process-wide context manager that
  serializes writers through a single choke point and emits a WARNING
  when a write holds the lock > 1 s.
- **Never kill the API with `kill -9`.** Use SIGTERM so the lifespan
  shutdown hook runs and truncates the WAL checkpoint cleanly.
- **Never copy the DB file while the API is running.** Always use
  `scripts/ops/backup_nima_db.py` — it takes a read lock via
  `BEGIN IMMEDIATE` before copying so in-flight writers finish first.
- **Never put the DB on a network share, iCloud Drive, Dropbox, or
  any syncing folder.** SQLite's locking model depends on POSIX
  advisory locks that most syncing filesystems silently break.
- **Never run two NIMA processes against the same DB at the same
  time.** The startup double-writer detector
  (`detect_concurrent_writers`) logs at ERROR when it sees a
  competing writer — investigate immediately.

## What the runtime does for you

- **Safety pragmas** (WAL, synchronous=NORMAL, busy_timeout=5s,
  mmap=256MB, cache=64MB, wal_autocheckpoint=1000) are applied on
  every connection open.
- **Startup integrity gate** runs `PRAGMA quick_check` on the first
  open of each DB path and flips the health flag to CORRUPT on any
  failure.
- **`guard_db_errors`** wraps every query site in the retrieval
  pipeline so a mid-query corruption becomes a logged ERROR + health
  flip + empty signal, not a pipeline crash.
- **Signal degradation** auto-drops keyword FTS5 once the health flag
  is CORRUPT.
- **Background monitor** re-checks every 5 minutes and logs loudly on
  any drift from healthy.
- **Metrics** (`/federation/metrics`) report
  `nima_db_integrity_status`, `nima_retrieve_latency_ms`,
  `nima_signal_latency_ms`, and `nima_signal_orphaned_total`.

## Escalation

If `repair_nima_db.py --execute` reports `FAIL: repaired copy does
not pass integrity_check`, the corruption is bad enough that
`VACUUM INTO` could not rebuild a clean copy. Do NOT swap. Options:

1. Restore from the most recent backup in `~/.nima/backups/`.
2. Run `sqlite3 .recover` (sqlite's disaster-recovery mode) and pipe
   the output into a fresh DB file, then re-run the repair script on
   the recovered file.
3. Open an incident — the recovery path beyond `sqlite3 .recover` is
   project-specific and requires knowing which table matters most
   (usually `memory_nodes` with its `embedding` blobs).
