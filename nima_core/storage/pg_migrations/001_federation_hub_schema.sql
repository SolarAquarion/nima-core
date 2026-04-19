-- NIMA Federation Hub — PostgreSQL Schema
-- Migration 001: initial federation hub tables + indexes
--
-- Prerequisites: PostgreSQL 14+ with pgvector and Apache AGE extensions.
-- Run once on a fresh database:
--   psql -U nima -d nima -f 001_federation_hub_schema.sql
--
-- Safe to re-run (all statements use IF NOT EXISTS / ON CONFLICT DO NOTHING).

-- ── Extensions ────────────────────────────────────────────────────────────────

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS age;

-- ── memory_nodes ─────────────────────────────────────────────────────────────
-- Full NIMA memory schema mirrored to PostgreSQL for federated hub storage.
-- Federation-specific columns: namespace, origin_node, origin_local_id,
-- federation_sync_status, federation_forget_pending, hub_memory_id.

CREATE TABLE IF NOT EXISTS memory_nodes (
    id                        bigserial PRIMARY KEY,
    timestamp                 bigint,
    layer                     text,
    text                      text,
    summary                   text,
    who                       text,
    affect_json               text,
    session_key               text,
    conversation_id           text,
    turn_id                   text,
    created_at                bigint,
    embedding                 vector(768),
    fe_score                  real,
    strength                  real,
    decay_rate                real,
    last_accessed             bigint,
    is_ghost                  integer        DEFAULT 0,
    dismissal_count           integer        DEFAULT 0,
    themes                    text,
    recall_total              integer        DEFAULT 0,
    recall_successes          integer        DEFAULT 0,
    bayes_confidence          real           DEFAULT 0.5,
    workspace_path            text,
    core_fact                 text,
    extraction_status         text           DEFAULT 'pending',
    topic                     text,
    affect_signal             text,
    importance_hint           real,
    memory_type               text,
    relationships             text,
    entities                  text,
    embedding_dim             integer,
    uncertainty               real           DEFAULT 0.0,
    consolidation_epoch       integer,
    last_consolidated         bigint,
    neighbor_mean_sim         real           DEFAULT 0.0,
    lobe                      text,
    region                    text,
    cortex                    text,
    ner_status                text           DEFAULT 'pending',
    namespace                 text           DEFAULT 'lilu',
    dedup_hash                text,
    session_context           text,
    tags_json                 text,
    importance                real           DEFAULT 0.5,
    mcp_id                    text,
    origin_node               text,
    origin_local_id           integer,
    federation_sync_status    text           DEFAULT 'local',
    federation_forget_pending integer        DEFAULT 0,
    hub_memory_id             bigint
);

-- Unique constraint for idempotent leaf push (ON CONFLICT DO NOTHING).
-- Partial index allows multiple NULL-origin rows (hub-local memories).
-- IMPORTANT: the ON CONFLICT clause in pg_storage.ingest_memory must include
-- the matching WHERE predicate, otherwise PostgreSQL raises "no unique constraint
-- matching ON CONFLICT specification":
--   ON CONFLICT (origin_node, origin_local_id)
--   WHERE origin_node IS NOT NULL AND origin_local_id IS NOT NULL DO NOTHING
CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_nodes_origin
    ON memory_nodes (origin_node, origin_local_id)
    WHERE origin_node IS NOT NULL AND origin_local_id IS NOT NULL;

-- pgvector HNSW index for cosine similarity search (primary retrieval path)
-- Tune maintenance_work_mem before building on large corpora:
--   SET maintenance_work_mem = '512MB';
-- m=16 (default), ef_construction=64 balances build time vs recall.
-- Raise ef_construction to 128 for higher recall at the cost of slower builds.
CREATE INDEX IF NOT EXISTS idx_mn_embedding
    ON memory_nodes USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- Supporting indexes
CREATE INDEX IF NOT EXISTS idx_mn_namespace   ON memory_nodes (namespace);
CREATE INDEX IF NOT EXISTS idx_mn_origin      ON memory_nodes (origin_node);
CREATE INDEX IF NOT EXISTS idx_mn_created     ON memory_nodes (created_at);
CREATE INDEX IF NOT EXISTS idx_mn_fed_sync    ON memory_nodes (federation_sync_status);
CREATE INDEX IF NOT EXISTS idx_mn_conv        ON memory_nodes (conversation_id);
CREATE INDEX IF NOT EXISTS idx_mn_dedup       ON memory_nodes (dedup_hash);

-- Partial indexes for background worker queue predicates (avoids full-table scans)
CREATE INDEX IF NOT EXISTS idx_mn_ner_pending
    ON memory_nodes (id)
    WHERE ner_status = 'pending' AND is_ghost = 0;

CREATE INDEX IF NOT EXISTS idx_mn_embed_pending
    ON memory_nodes (id)
    WHERE embedding IS NULL AND is_ghost = 0;

-- Full-text search index (used by /narrative text-query path)
CREATE INDEX IF NOT EXISTS idx_mn_text
    ON memory_nodes USING gin (to_tsvector('english', text));

-- ── admission_keys ────────────────────────────────────────────────────────────
-- Tracks admitted leaf nodes. Dual-written from SQLite on /admit;
-- PG is authoritative for revocation checks on hub startup.

CREATE TABLE IF NOT EXISTS admission_keys (
    node_id             text    PRIMARY KEY,
    ed25519_public_key  text    NOT NULL DEFAULT '',
    status              text    DEFAULT 'active',
    admitted_at         bigint,
    revoked_at          bigint
);

-- ── user_groups ──────────────────────────────────────────────────────────────
-- Admin-provisioned namespace grants. A row here adds group_namespace to the
-- JWT namespace set for all requests from user_id. Read by /groups endpoint.

CREATE TABLE IF NOT EXISTS user_groups (
    user_id          text NOT NULL,
    group_namespace  text NOT NULL,
    PRIMARY KEY (user_id, group_namespace)
);

CREATE INDEX IF NOT EXISTS idx_ug_user ON user_groups (user_id);

-- ── admission_tokens ──────────────────────────────────────────────────────────
-- Single-use tokens minted by federation_mint_admission_token.py.
-- Consumed at /admit and never reused.

CREATE TABLE IF NOT EXISTS admission_tokens (
    token           varchar(255) PRIMARY KEY,
    node_id_hint    varchar(255) NOT NULL,
    expires_at      bigint       NOT NULL,
    consumed_at     bigint
);
