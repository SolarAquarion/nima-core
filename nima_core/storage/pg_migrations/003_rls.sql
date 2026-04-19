-- Migration 003: Row-Level Security for namespace tenant isolation
-- Safe to re-run (all statements are idempotent).
--
-- After applying this migration, every query against memory_nodes must
-- set the session variable: SET LOCAL nima.namespace = 'ns1,ns2,...'
-- The hub application does this in _PGConn.__enter__ when namespaces are known.
-- The nima_reader role is used for all application queries.

-- Create read role if it doesn't exist (idempotent via DO block)
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nima_reader') THEN
        CREATE ROLE nima_reader;
    END IF;
END
$$;

GRANT SELECT, INSERT, UPDATE, DELETE ON memory_nodes TO nima_reader;
GRANT SELECT ON admission_keys TO nima_reader;
GRANT SELECT, INSERT, UPDATE, DELETE ON user_groups TO nima_reader;
GRANT SELECT, INSERT, UPDATE, DELETE ON admission_tokens TO nima_reader;

ALTER TABLE memory_nodes ENABLE ROW LEVEL SECURITY;

-- Policy: rows are visible when namespace matches the session variable.
-- nima_reader role gets the filter; superuser/owner bypass RLS by default.
-- The OR condition handles admin queries that set nima.namespace='*'.
-- Wrapped in DO block for idempotent re-runs (CREATE POLICY has no IF NOT EXISTS).
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE tablename = 'memory_nodes' AND policyname = 'memory_namespace_isolation'
    ) THEN
        CREATE POLICY memory_namespace_isolation
            ON memory_nodes
            FOR ALL
            TO nima_reader
            USING (
                current_setting('nima.namespace', true) = '*'
                OR namespace = ANY(
                    string_to_array(
                        current_setting('nima.namespace', true),
                        ','
                    )
                )
            );
    END IF;
END
$$;
