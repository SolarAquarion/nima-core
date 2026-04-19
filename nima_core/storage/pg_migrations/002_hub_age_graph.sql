-- NIMA Federation Hub — Apache AGE Knowledge Graph Bootstrap
-- Migration 002: create the hub-side AGE graph used by the NER pipeline.
--
-- Prerequisite: migration 001 (which installs the ``age`` extension) has
-- already been applied. Safe to re-run — the create_graph call is
-- guarded against the ag_catalog.ag_graph registry.
--
-- Vertex labels created at runtime by nima_core/federation/pg_graph.py:
--   Memory   — one per row in public.memory_nodes (keyed by hub_id).
--              Attributes: hub_id (bigint), namespace (text),
--              origin_node (text).
--   HubNode  — one per leaf node that has ever authored a memory.
--              Attributes: node_id (text).
--   Entity   — one per unique (name, entity_type) pair extracted by NER.
--              Attributes: name (text, lowercased), entity_type (text).
--
-- Edge labels created at runtime:
--   MENTIONS     — Memory -> Entity (carries confidence: real).
--   AUTHORED_BY  — Memory -> HubNode.
--   Dynamic      — Entity -> Entity, label = ontology relation name
--                  (KNOWS, WORKS_ON, PART_OF, DISCUSSES, TRIGGERED,
--                   EXPERIENCED, COLLABORATED_WITH, RELATED_TO,
--                   FEATURES, AFFILIATED_WITH, LOCATED_AT). Sanitized
--                  to /^[A-Z][A-Z0-9_]{0,63}$/ before use.
--                  Carries fact (text).

-- Load AGE extension into this session.
LOAD 'age';
SET search_path = ag_catalog, "$user", public;

-- Create graph if not exists (AGE's create_graph is not idempotent on its
-- own — guard against duplicate creation via the ag_graph registry).
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM ag_catalog.ag_graph WHERE name = 'nima_kg'
    ) THEN
        PERFORM create_graph('nima_kg');
    END IF;
END
$$;

-- Property index on Entity.name for fast vertex lookups in MATCH/MERGE queries.
-- create_property_index is a no-op if the index already exists.
SELECT create_property_index('nima_kg', 'Entity', 'name');
