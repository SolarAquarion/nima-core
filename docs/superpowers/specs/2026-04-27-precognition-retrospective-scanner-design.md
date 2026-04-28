# Precognition: Retrospective Scanner Design

**Date:** 2026-04-27  
**Status:** Approved — ready for implementation planning  
**Replaces:** Statistical pattern miners (n-gram, Markov, entity-lifecycle, affect-dynamics)

---

## Problem

The existing precognition system mines statistical co-occurrence patterns from memory (n-grams, Markov chains) and asks an LLM to generate predictions from those stats. The output is random and not useful — it predicts what topics *might* appear next based on frequency, not what actually needs attention.

The user needs an intelligent cron job that reads recent work history and surfaces specific, actionable threads that look unresolved or might need follow-up.

---

## Goal

Replace the statistical miners with a semantic retrospective scanner that:
1. Reads memories from the last 14 days (recency-weighted)
2. Uses an LLM to extract unresolved threads (tasks, projects, people, issues, decisions)
3. Stores results as `FollowUpItem`s in `nima.db`
4. Surfaces the top 3–5 as a brief proactive message at session start

---

## Architecture

```
[Cron — every 4h]
  RetrospectiveScanner
    → query memory_nodes (14d, recency-weighted)
    → batch into chunks (~40 memories each)
    → LLM structured prompt → FollowUpItem list
    → dedup by normalized subject (lowercase, stripped, exact match within 24h)
    → FollowUpStore (nima.db, follow_up_items table)

[Session start]
  get_session_briefing()
    → query top 3-5 FollowUpItems by urgency
    → format as brief human-readable message
    → inject into session context
```

---

## Components

### RetrospectiveScanner (`nima_core/precognition/retrospective_scanner.py`)

- Queries `memory_nodes` for last 14 days, ordered by `timestamp DESC`
- Applies recency weighting: memories ≤3d get urgency boost, older decay to 0.3 floor
- Batches memories ~40 per LLM call
- Merges + deduplicates results across batches by subject similarity
- Wrapped by existing `CircuitBreaker` for graceful degradation

### FollowUpStore (`nima_core/precognition/storage.py` — extended)

- Adds `follow_up_items` table via migration 008
- Deduplication: same subject string within 24h window → skip insert
- Dismissed items (`dismissed = 1`) excluded from all queries
- Old `precognitions` table retired (kept in schema for backwards compat, no new writes)

### Session Briefing (`nima_core/precognition/context_generator.py` — repurposed)

- `get_session_briefing()` replaces `get_prep_context()`
- Queries top 5 `follow_up_items` by `urgency DESC` where `dismissed = 0`
- Returns `None` if no items exist (no message shown)
- Format: compact bullet list with age and one-line summary

### Engine (`nima_core/precognition/engine.py` — gutted)

- `NimaPrecognition.run_mining_cycle()` → calls `RetrospectiveScanner.scan()`
- `NimaPrecognition.inject()` → calls `get_session_briefing()`
- Removes all references to `PatternMiner`, `PrecognitionPredictor`, statistical miners

### precog_actions.py (simplified)

- `prepare()` simplified — no longer classifies predictions into categories or runs bulk action prep
- Action helpers (`git_status`, `open_prs`, `ci_status`, `recent_errors`) kept as optional enrichment
- Future: if a `follow_up_item` of type `task`/`project` is detected with coding context, can enrich with `open_prs` / `git_status`

---

## Data Model

### FollowUpItem

```python
{
  "type": "task" | "project" | "person" | "issue" | "decision",
  "subject": str,        # specific name or topic
  "summary": str,        # one sentence: what might need attention
  "last_seen_days": int, # days since last memory mention
  "urgency": float,      # 0.0–1.0, recency + signal strength
  "memory_ids": list[str]  # source memory IDs for traceability
}
```

### Migration 008 — follow_up_items table

```sql
CREATE TABLE IF NOT EXISTS follow_up_items (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  subject TEXT NOT NULL,
  summary TEXT NOT NULL,
  last_seen_ms INTEGER NOT NULL,
  urgency REAL NOT NULL,
  memory_ids TEXT,           -- JSON array of memory_node IDs
  scanned_at_ms INTEGER NOT NULL,
  dismissed INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_follow_up_urgency
  ON follow_up_items (dismissed, urgency DESC);
```

---

## LLM Prompt

Sent once per memory batch (~40 memories). System role is omitted; instruction is in the user turn for compatibility with local models.

```
You are analyzing a person's recent memory log to find things that might need follow-up.

Below are memories from the past 14 days (most recent first).
For each unresolved thread you identify, return a JSON object.

Look for:
- Tasks or projects that were started but not marked complete
- People who were mentioned in context of something time-sensitive
- Issues or bugs that were raised but no resolution followed
- Decisions that were deferred or left open
- Anything that reads like "we should..." or "need to..." or "following up on..."

Return ONLY a JSON array. Each item:
{
  "type": "task|project|person|issue|decision",
  "subject": "<specific name or topic>",
  "summary": "<one sentence: what might need attention and why>",
  "last_seen_days": <int>,
  "urgency": <0.0-1.0>,
  "memory_ids": ["<id>", ...]
}

If nothing needs follow-up, return [].

Memories:
{memories}
```

---

## Session Briefing Format

```
🔁 Things that might need attention:
• [2d] PR #334 — opened for review, no activity since
• [3d] JWT auth flow with Alex — debugging session, unclear if resolved
• [6d] Payment webhook integration — was in progress, no completion noted
• [9d] Nima precognition redesign — plan drafted, implementation not started
```

- Max 5 items, urgency-sorted
- Only shown when ≥1 item exists
- Items older than 14 days filtered at query time (not deleted — `last_seen_ms` check)
- Dismissed items excluded via `dismissed = 1` filter

---

## Files Changed

### Deleted
- `nima_core/precognition/scoring.py`
- `nima_core/precognition/miner.py`
- `nima_core/precognition/predictor.py`
- `nima_core/precognition/miners/affect_dynamics.py`
- `nima_core/precognition/miners/entity_lifecycle.py`
- `nima_core/precognition/miners/sequence_ngram.py`
- `nima_core/precognition/miners/temporal_markov.py`
- `nima_core/precognition/miners/__init__.py`

### Created
- `nima_core/precognition/retrospective_scanner.py`
- `nima_core/storage/migrations/008_follow_up_items.sql`

### Modified
- `nima_core/precognition/engine.py` — replace mining cycle, use RetrospectiveScanner
- `nima_core/precognition/storage.py` — add follow_up_items table, add store/query/dismiss methods
- `nima_core/precognition/context_generator.py` — replace get_prep_context with get_session_briefing
- `nima_core/cognition/precog_actions.py` — simplify prepare(), keep action helpers
- `nima_core/precognition/__init__.py` — update exports

---

## What Does NOT Change

- `circuit_breaker.py` — unchanged
- `feedback.py` — unchanged (future: mark items resolved)
- `hebbian_seeder.py` — unchanged
- `__main__.py` — minor update to call new scan cycle
- Injection surface — same entry point, new content

---

## Success Criteria

- Cron run produces ≥1 follow-up item from a DB with 14 days of real memories
- Session briefing message is specific (names real subjects, not generic topics)
- No item surfaces more than once per 24h for the same subject
- Dismissed items never resurface
- Full test suite stays green (463+ passing)
- No raw `sqlite3.connect` calls (uses `open_nima_db`)
