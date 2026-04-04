-- Precognition V2 Schema Migration
-- Idempotent: safe to run multiple times via try/except per statement

-- V2 column extensions to precognitions table
-- NOTE: No CHECK constraints on ALTER columns — SQLite does not support ADD COLUMN with CHECK.
-- 'pattern' is the default for v1 rows; v2 code writes specific types.
ALTER TABLE precognitions ADD COLUMN prediction_type TEXT DEFAULT 'pattern';
ALTER TABLE precognitions ADD COLUMN trigger_entities TEXT;
ALTER TABLE precognitions ADD COLUMN source_predictors TEXT;
ALTER TABLE precognitions ADD COLUMN rrf_score REAL;
ALTER TABLE precognitions ADD COLUMN hit_count INTEGER DEFAULT 0;
ALTER TABLE precognitions ADD COLUMN miss_count INTEGER DEFAULT 0;
ALTER TABLE precognitions ADD COLUMN category TEXT;

-- Unified pattern store for all miner outputs
CREATE TABLE IF NOT EXISTS precog_patterns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern_type TEXT NOT NULL CHECK(pattern_type IN (
        'temporal_markov', 'sequence_ngram', 'entity_lifecycle',
        'affect_dynamics', 'agent_workflow', 'weight'
    )),
    pattern_key TEXT NOT NULL,
    pattern_json TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.5,
    evidence_count INTEGER DEFAULT 0,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    status TEXT DEFAULT 'active' CHECK(status IN ('active', 'stale', 'archived')),
    UNIQUE(pattern_type, pattern_key)
);

-- Prediction accuracy tracking (feedback loop)
CREATE TABLE IF NOT EXISTS prediction_accuracy (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    prediction_id INTEGER REFERENCES precognitions(id),
    outcome TEXT NOT NULL CHECK(outcome IN ('hit', 'miss', 'expired', 'resolved', 'evaluated')),
    confidence_at_time REAL,
    actual_task TEXT,
    latency_sec INTEGER,
    recorded_at TEXT NOT NULL
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_precog_patterns_type ON precog_patterns(pattern_type);
CREATE INDEX IF NOT EXISTS idx_precog_patterns_key ON precog_patterns(pattern_type, pattern_key);
CREATE INDEX IF NOT EXISTS idx_prediction_accuracy_pred ON prediction_accuracy(prediction_id);
CREATE INDEX IF NOT EXISTS idx_prediction_accuracy_outcome ON prediction_accuracy(outcome);
CREATE INDEX IF NOT EXISTS idx_precognitions_type ON precognitions(prediction_type);
CREATE INDEX IF NOT EXISTS idx_precognitions_status ON precognitions(status);
