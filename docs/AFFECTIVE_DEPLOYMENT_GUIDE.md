# Affective Core Deployment Migration Guide

## Overview

This guide covers deploying the Next-Generation Affective Core to production. The affective system now integrates deeply with NIMA's unified database, enabling emotion-aware memory retrieval, Hebbian learning, and federation-scale emotional awareness.

## What's New

### 1. Database Schema (3 New Tables)

- **`memory_affective_tags`**: 7D Panksepp affect vectors for every memory
- **`entity_affective_profiles`**: Learned emotional signatures per entity
- **`response_patterns`**: Hebbian learning patterns (user_affect → response_affect → outcome)

### 2. Automatic Memory Tagging

Every `/memorize` request now automatically:
- Detects emotion from input/output text
- Stores 7D Panksepp vectors
- Tags with valence (positive/negative/neutral)

### 3. New API Endpoints

```python
POST /retrieve/affective     # Query by emotional resonance
GET  /entity/{id}/affect     # Get entity's affective profile
POST /affect/pattern         # Record response patterns
POST /affect/optimal         # Get learned optimal responses
POST /affect/broadcast       # Receive federation affect updates
GET  /affect/network         # Network emotional summary
```

### 4. Hebbian Learning

- Records which response affect patterns work best
- Automatically learns optimal responses per context
- Adaptive learning rates via `HebbianTuner`

### 5. Federation Integration

- Broadcast affective states across gateways
- Network-wide emotional awareness
- `should_be_cautious()` for distributed caution

---

## Deployment Steps

### Step 1: Database Migration (Automatic)

The new tables are created automatically on first connection. No manual migration needed.

**Verification:**
```bash
python -c "from nima_core.storage.unified_db import get_unified_conn; conn = get_unified_conn(); tables = [r[0] for r in conn.execute(\"SELECT name FROM sqlite_master WHERE type='table'\")]; print('memory_affective_tags' in tables)"
# Should print: True
```

### Step 2: Backfill Existing Memories (Optional)

Run the backfill script to add affect tags to existing memories:

```bash
# Dry run first (preview what would be done)
python scripts/migrate_affective_backfill.py --dry-run

# Live run (actually update database)
python scripts/migrate_affective_backfill.py --live --batch-size 1000

# Backfill specific date range only
python scripts/migrate_affective_backfill.py --live --since 2024-01-01 --until 2024-12-31
```

**Performance:**
- ~1000 memories/minute on modern hardware
- Non-blocking (uses WAL mode)
- Can be run incrementally

**Impact:**
- No downtime required
- Existing functionality unchanged
- Affective retrieval works immediately for new memories
- Backfill enables retrieval for historical memories

### Step 3: API Server Restart

Restart the NIMA API server to enable new endpoints:

```bash
# If running via systemd
sudo systemctl restart nima-api

# If running manually
pkill -f "nima_core/api/server.py"
python -m nima_core.api.server &
```

**Verification:**
```bash
curl http://localhost:8766/health | jq
# Should include "affective_ready": true
```

### Step 4: Configure Hebbian Learning (Optional)

Tweak learning rates for your use case:

```python
from nima_core.cognition.hebbian_tuner import LearningRateConfig, HebbianTuner

config = LearningRateConfig(
    base_rate=0.05,           # Default learning rate
    min_rate=0.01,            # Minimum rate
    max_rate=0.5,             # Maximum rate (new patterns, errors)
    recency_decay=0.95,       # Decay per day for forgotten patterns
    confidence_threshold=10,  # Min occurrences for "mature" patterns
)

tuner = HebbianTuner(config)
```

### Step 5: Enable Federation (Optional)

For multi-gateway deployments:

```python
from nima_core.federation.client import FederationAffectiveState

affect_state = FederationAffectiveState(gateway_id="my-gateway")

# Broadcast your affective state
affect_state.broadcast_affect([0.7, 0.0, 0.0, 0.0, 0.5, 0.0, 0.3])

# Check if network is distressed
if affect_state.should_be_cautious():
    print("Network shows elevated FEAR/RAGE - be extra careful")
```

---

## Testing

### Run Affective Core Tests

```bash
# Run all affective tests
python -m pytest tests/test_affective_core.py -v

# Run specific component tests
python -m pytest tests/test_affective_core.py::TestAffectiveSchema -v
python -m pytest tests/test_affective_core.py::TestHebbianLearning -v
python -m pytest tests/test_affective_core.py::TestAffectiveIntegration -v
```

### Manual API Testing

```bash
# Test affective retrieval
curl -X POST http://localhost:8766/retrieve/affective \
  -H "Content-Type: application/json" \
  -d '{"target_affect": [0.8, 0.0, 0.0, 0.0, 0.0, 0.0, 0.2], "top_k": 5}'

# Test pattern recording
curl -X POST http://localhost:8766/affect/pattern \
  -H "Content-Type: application/json" \
  -d '{"user_affect_sig": "SEEKING-0.8", "response_affect_sig": "CARE-0.6", "context_topic": "bugs", "outcome": "positive", "engagement_score": 0.9}'

# Get optimal response
curl -X POST http://localhost:8766/affect/optimal \
  -H "Content-Type: application/json" \
  -d '{"user_affect_sig": "SEEKING-0.8", "context_topic": "bugs"}'

# Get network emotional state
curl http://localhost:8766/affect/network
```

---

## Monitoring

### Key Metrics

Track these metrics to monitor affective core health:

```python
from nima_core.cognition.hebbian_tuner import ProductionLearningRateProvider

provider = ProductionLearningRateProvider()
stats = provider.get_stats()

print(f"Cache hit rate: {stats['hit_rate']:.1%}")
print(f"Cache size: {stats['cache_size']}")
print(f"Fallbacks: {stats['fallback_count']}")
```

### Database Queries

```sql
-- Count memories with affective tags
SELECT COUNT(*) FROM memory_affective_tags;

-- Most common affects
SELECT dominant_affect, COUNT(*) as count
FROM memory_affective_tags
GROUP BY dominant_affect
ORDER BY count DESC;

-- Valence distribution
SELECT valence, COUNT(*) as count
FROM memory_affective_tags
GROUP BY valence;

-- Pattern learning progress
SELECT COUNT(*) as total_patterns,
       AVG(occurrence_count) as avg_occurrences,
       SUM(positive_count) / SUM(occurrence_count) as overall_success_rate
FROM response_patterns;
```

---

## Rollback Plan

If issues occur, rollback is simple:

1. **Stop API server** - Prevents new affective writes
2. **Restore previous code** - `git checkout <previous-commit>`
3. **Restart API server** - Back to previous version

**Data Safety:**
- New tables are additive (don't affect existing data)
- Existing memories continue to work without affective tags
- Affective retrieval gracefully degrades if tags missing

---

## Troubleshooting

### Issue: Affective tagging not working

**Check:**
```python
from nima_core.cognition.emotion_detection import detect_affect_from_text
print(detect_affect_from_text("I love this!"))
# Should return affects dict with CARE/PLAY
```

### Issue: Hebbian patterns not recording

**Check database:**
```sql
SELECT COUNT(*) FROM response_patterns;
-- Should increase after /affect/pattern calls
```

### Issue: Affective retrieval returns empty

**Check:**
1. Memories have been tagged: `SELECT COUNT(*) FROM memory_affective_tags;`
2. Run backfill if needed: `python scripts/migrate_affective_backfill.py --live`

### Issue: High memory usage

**Tuning:**
```python
# Reduce cache size in HebbianTuner
provider = ProductionLearningRateProvider(cache_size=500)  # Default 1000
```

---

## Performance Considerations

### Memory

- Affective tags add ~200 bytes per memory
- 1M memories ≈ 200MB additional storage
- Indexes are lightweight (B-tree)

### Query Performance

| Operation | Latency (10k memories) | Latency (100k memories) |
|-----------|------------------------|-------------------------|
| Tag memory | ~2ms | ~2ms |
| Affective retrieval | ~15ms | ~50ms |
| Pattern lookup | ~1ms | ~1ms |
| Optimal response | ~3ms | ~5ms |

### Scaling Tips

1. **Use batch backfill** - Don't backfill all at once
2. **Monitor cache hit rate** - Adjust cache_size if <80%
3. **Prune old patterns** - Patterns inactive >90 days can be removed

---

## Future Enhancements

- **Real-time affect streaming** - WebSocket for live affect updates
- **Multi-modal affect** - Image/video emotion detection
- **Affective clustering** - Group similar emotional memories
- **Predictive affect** - Anticipate user emotional state

---

## Support

For issues or questions:
- GitHub Issues: https://github.com/lilubot/nima-core/issues
- Documentation: https://nima-core.ai/docs
- Changelog: [CHANGELOG.md](../CHANGELOG.md)
