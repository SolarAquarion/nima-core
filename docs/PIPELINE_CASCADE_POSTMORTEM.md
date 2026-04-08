# Pipeline Cascade Postmortem

**Date:** 2026-04-08
**Incident:** Infinite dispatch cascade — heartbeat session re-triggering pipeline runs, creating 500+ subagent sessions

---

## Root Causes (8 issues, 3 systemic)

The cascade was caused by three systemic failures working together:
1. **No session role isolation** — heartbeat has orchestrator capabilities
2. **No cross-process circuit breaker** — ConvergenceGuard resets per process
3. **No idempotency** — same task spawns fresh pipeline runs

Issues 1, 2, 6, 8 are variations of the same root: the gateway has no concept of session roles. Issues 3, 4, 7 are pipeline-internal bugs. Issue 5 is a consequence of 1.

---

## Issue-by-Issue Analysis

### 1. Heartbeat Session Has Orchestrator Capabilities

**Status:** Hotfix applied (removed `sessions_spawn` from gateway tools.allow)
**Proper fix:** Session role system — see `docs/SESSION_ROLE_SYSTEM_DESIGN.md`

### 2. `generate_slug()` Creates Duplicate Projects

**Status:** FIXED
- Slug generation already uses deterministic MD5 hash (not `secrets.token_hex`)
- `scaffold()` now resumes existing projects instead of `shutil.rmtree`
- File: `nova-hive/core/intake.py`

### 3. TaskPoller Fires REPLAN on Completed Work

**Status:** FIXED
- Added terminal state check (`"complete"`, `"verified"`) to stall detection
- Tasks in terminal states are now unregistered before stall logic runs
- File: `nova-hive/core/polling.py:291`

**Root cause:** The poller's stall detection ran before checking for terminal states beyond `"done"` and `"failed"`. States like `"complete"` and `"verified"` were treated as non-terminal, causing stall detection to fire on finished work.

### 4. Skill Enricher Missing Attestation for Stella

**Status:** Already mitigated in code
- `dispatch.py:1020-1028` soft-skips attestation for `code` and `research` capabilities
- `dispatch.py:934` also exempts `code` and `research` from global attestation check
- If still triggering, verify the capability string being passed is exactly `"code"`

**Remaining risk:** If Stella's tasks are dispatched with a capability other than `"code"` (e.g., `"coding"`, `"implementation"`), the soft-skip won't match. The dispatch stage should normalize capability strings.

### 5. Multiple Discord Sessions Competing

**Status:** Not yet fixed
**Fix:** Same session role system as Issue 1. The thread session (`agent:main:discord:channel:1491103294112665791`) should have `announcePolicy: "suppress"` so it doesn't receive completion events from the parent channel's pipelines.

### 6. No Circuit Breaker on Agent Spawning

**Status:** Partially exists, insufficient

`ConvergenceGuard` in `convergence_guard.py` has:
- Global circuit breaker (threshold=50 failures)
- Per-task max replans (default 3)
- Rate limiter (10/min)
- Storm detection (20 in 60s)

**Problem:** All state is class-level (`_global_circuit_open`, etc.) — it persists within a single Python process but resets when `sessions_spawn` creates a new process. Each heartbeat-spawned pipeline is a fresh process with a fresh guard.

**Fix needed — cross-process circuit breaker:**

```python
# convergence_guard.py — persist state to disk
GUARD_STATE_PATH = Path(os.environ.get(
    "HIVE_GUARD_STATE",
    Path.home() / ".openclaw" / "state" / "convergence-guard.json"
))

class ConvergenceGuard:
    def _load_global_state(self) -> dict:
        """Load circuit breaker state from disk (shared across processes)."""
        try:
            return json.loads(GUARD_STATE_PATH.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {"failure_count": 0, "circuit_open": False, "opened_at": None}

    def _save_global_state(self, state: dict) -> None:
        """Persist circuit breaker state to disk."""
        GUARD_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        GUARD_STATE_PATH.write_text(json.dumps(state))

    def _is_global_circuit_open(self) -> bool:
        state = self._load_global_state()
        if not state["circuit_open"]:
            return False
        # Auto-recover after recovery period
        if state["opened_at"] and (time.time() - state["opened_at"]) > self.circuit_breaker_recovery:
            state["circuit_open"] = False
            state["failure_count"] = 0
            self._save_global_state(state)
            return False
        return True
```

**Additionally — gateway-level spawn rate limit:**
The gateway itself should enforce a per-session spawn rate. Add to `openclaw.json`:

```json
"gateway": {
  "spawnLimits": {
    "maxPerSession": 10,
    "maxPerSessionPerHour": 20,
    "maxGlobalPerMinute": 30
  }
}
```

### 7. Pipeline Doesn't Know When to Stop

**Status:** Partially fixed by Issue 2 fix (deterministic slugs + resume)

**Remaining issues:**
- Pipeline process doesn't exit after `CompletionReport` is returned
- No idempotency check at `Pipeline.run()` level

**Fix needed in `pipeline.py`:**

```python
def run(self, task_description: str, ...) -> CompletionReport:
    # Check if task already completed
    slug = self.intake.generate_slug(task_description)
    try:
        existing = self.intake.load(slug)
        if existing.state == ProjectState.COMPLETE:
            logger.info("Task %s already completed — returning cached report", slug)
            return CompletionReport(
                status="complete",
                manifest=existing,
                skipped_reason="already_completed",
            )
    except FileNotFoundError:
        pass  # New task, proceed normally

    # ... existing pipeline logic ...
```

### 8. Subagent Completion Events Trigger Parent Responses

**Status:** Not yet fixed (same root cause as Issue 1)
**Fix:** The session role system's `announcePolicy: "suppress"` prevents completion messages from reaching sessions that shouldn't act on them.

For sessions that *should* receive completions but not re-dispatch, the system prompt constraint is the defense:

> "When you receive a subagent completion announcement, acknowledge it and update your status tracking. Do NOT spawn new agents or trigger new pipeline runs in response to completion events."

---

## Fix Priority

| Priority | Issue | Fix Location | Effort |
|----------|-------|-------------|--------|
| P0 (done) | 1 - Heartbeat | openclaw.json hotfix | Done |
| P0 (done) | 2 - Slug dedup | nova-hive/core/intake.py | Done |
| P0 (done) | 3 - Stall detection | nova-hive/core/polling.py | Done |
| P1 | 6 - Circuit breaker | nova-hive/core/convergence_guard.py + openclaw.json | Medium |
| P1 | 7 - Pipeline idempotency | nova-hive/core/pipeline.py | Small |
| P1 | 1,5,8 - Session roles | openclaw gateway (see SESSION_ROLE_SYSTEM_DESIGN.md) | Large |
| P2 | 4 - Attestation normalization | nova-hive/core/stages/dispatch.py | Small |

## Files Changed

| File | Repo | Change |
|------|------|--------|
| `openclaw.json` | config | Removed `sessions_spawn` from gateway tools (hotfix) |
| `core/intake.py` | nova-hive | Resume existing projects instead of rmtree; added logger |
| `core/polling.py` | nova-hive | Terminal state check before stall detection |
