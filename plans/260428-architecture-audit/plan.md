# NIMA Core — Architecture Audit Work Plan (2026-04-28)

**Source:** `architecture-audit.md` (same directory)
**Scope:** Tech debt + open questions from §7.2 and §7.3

---

## Audit Correction

The audit (§7.2) states `connection_pool.py` is dead code. **This is wrong.**
`hebbian_updater.py` (7 sites) and `protocol_store.py` (1 site) import and use
`get_pool()`, which opens raw `sqlite3.connect` connections that bypass
`_CheckpointOnCloseConn`. The actual fix is to migrate those two callers to
`open_nima_db`, then delete the pool file.

---

## Phases

| # | Phase | Risk | Effort | Status |
|---|-------|------|--------|--------|
| 1 | [Trivial Fixes](phase-01-trivial-fixes.md) | None | ~30 min | pending |
| 2 | [Connection Pool Migration](phase-02-connection-pool-migration.md) | Low-Medium | ~3 h | pending |
| 3 | [extraction_status Normalization](phase-03-extraction-status-normalization.md) | Low | ~1.5 h | pending |
| 4 | [Hub Observability](phase-04-hub-observability.md) | Low | ~1.5 h | pending |
| 5 | [Thalamic Cache Per-Namespace](phase-05-thalamic-cache.md) | Medium | ~2.5 h | pending |

**Out of scope this session:**
- Dream JSON → nima.db consolidation (Session-C; larger redesign)
- Hub fallback chain depth (all 4 layers are intentional — see §7.3 Q3 notes in phase-04)
- `_keyword_vector_threshold=8` re-validation (needs production query logs)
- Writer lock race stress test (needs dedicated contention harness)
- AGE auto-recovery (infrastructure scope; document in phase-04)
- `/scripts/` inventory (documentation task; track in issues)

---

## Key Dependencies

Phase 2 must run before `connection_pool.py` can be deleted.
Phases 1, 3, 4, 5 are fully independent and can run in any order (or parallel).

---

## Acceptance Criteria

- [ ] `test_no_raw_sqlite_connect.py` passes with zero violations after phase 2
- [ ] `grep -r "from nima_core.connection_pool" nima_core/` returns nothing after phase 2
- [ ] `python -m pytest tests/ -q` passes (all phases)
- [ ] No `extraction_status = 'enriched'` rows remain in nima.db after migration (phase 3)
- [ ] Hub fallback depth is observable via metrics (phase 4)
- [ ] Thalamic cache invalidation is scoped to the writing namespace, not global (phase 5)
