-- NIMA Federation Hub — Entity Resolution
-- Migration 004: entity inventory + resolution-pair queue for the hub-side
-- entity resolver worker. Idempotent (safe to re-run).
--
-- ``entity_inventory`` mirrors every (name, entity_type) pair that
-- ``pg_graph.upsert_entity_vertex`` writes into the AGE graph so the
-- resolver can run fast trigram similarity queries in plain PG. AGE
-- has no trigram/GIN support, which makes blocking by name prohibitive
-- inside Cypher.
--
-- ``entity_resolution_pairs`` is the work queue the resolver drains.
-- Rows are enqueued by the ``nima_enqueue_er_candidates`` trigger below
-- whenever a new inventory row appears; each row stores a pair of
-- candidate inventory ids, the trigram score, and a resolver status.

CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS entity_inventory (
    id              bigserial PRIMARY KEY,
    name            text   NOT NULL,
    entity_type     text   NOT NULL,
    canonical_id    bigint,
    namespaces      text[] DEFAULT '{}',
    mention_count   int    DEFAULT 0,
    first_seen_at   bigint DEFAULT extract(epoch from now())::bigint * 1000,
    last_merged_at  bigint,
    UNIQUE (name, entity_type)
);

CREATE INDEX IF NOT EXISTS idx_ei_trgm ON entity_inventory USING gin (name gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_ei_canonical ON entity_inventory (canonical_id);
CREATE INDEX IF NOT EXISTS idx_ei_type ON entity_inventory (entity_type);

CREATE TABLE IF NOT EXISTS entity_resolution_pairs (
    id              bigserial PRIMARY KEY,
    lo_id           bigint NOT NULL REFERENCES entity_inventory(id) ON DELETE CASCADE,
    hi_id           bigint NOT NULL REFERENCES entity_inventory(id) ON DELETE CASCADE,
    trgm_score      real,
    combined_score  real,
    status          text DEFAULT 'pending',
    decision_reason text,
    created_at      bigint DEFAULT extract(epoch from now())::bigint * 1000,
    decided_at      bigint,
    CHECK (lo_id < hi_id),
    UNIQUE (lo_id, hi_id)
);

CREATE INDEX IF NOT EXISTS idx_erp_pending ON entity_resolution_pairs (trgm_score DESC NULLS LAST, id ASC)
    WHERE status = 'pending';

-- Candidate-pair enqueue trigger: fires on every INSERT to entity_inventory
-- and seeds the resolver queue with any same-type rows within trigram
-- distance 0.45. Notifies the resolver via ``nima_hub_er`` so it wakes up.
CREATE OR REPLACE FUNCTION nima_enqueue_er_candidates() RETURNS trigger AS $$
BEGIN
    INSERT INTO entity_resolution_pairs (lo_id, hi_id, trgm_score)
    SELECT LEAST(NEW.id, ei.id), GREATEST(NEW.id, ei.id),
           similarity(NEW.name, ei.name)
    FROM entity_inventory ei
    WHERE ei.id <> NEW.id
      AND ei.entity_type = NEW.entity_type
      AND ei.canonical_id IS NULL
      AND NEW.canonical_id IS NULL
      AND similarity(NEW.name, ei.name) >= 0.45
    ON CONFLICT (lo_id, hi_id) DO NOTHING;
    PERFORM pg_notify('nima_hub_er', NEW.id::text);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS nima_er_enqueue_trg ON entity_inventory;
CREATE TRIGGER nima_er_enqueue_trg
    AFTER INSERT ON entity_inventory
    FOR EACH ROW EXECUTE FUNCTION nima_enqueue_er_candidates();
