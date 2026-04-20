"""Idempotent DDL to install PostgreSQL NOTIFY triggers on memory_nodes.

Call ``ensure_notify_triggers()`` once at hub startup (after the AGE graph
is confirmed reachable) to install or replace the two trigger functions that
fire ``pg_notify`` whenever a row becomes eligible for NER or embedding work.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

_NER_TRIGGER_SQL = """\
CREATE OR REPLACE FUNCTION nima_notify_ner_pending() RETURNS trigger AS $$
BEGIN
  IF COALESCE(NEW.is_ghost, 0) = 0 AND NEW.ner_status = 'pending' THEN
    IF TG_OP = 'INSERT'
       OR (TG_OP = 'UPDATE' AND (
             OLD.ner_status IS DISTINCT FROM NEW.ner_status
             OR OLD.is_ghost IS DISTINCT FROM NEW.is_ghost
           )) THEN
      PERFORM pg_notify('nima_hub_ner', NEW.id::text);
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS nima_notify_ner_pending_trg ON public.memory_nodes;
CREATE TRIGGER nima_notify_ner_pending_trg
  AFTER INSERT OR UPDATE OF ner_status, is_ghost ON public.memory_nodes
  FOR EACH ROW EXECUTE FUNCTION nima_notify_ner_pending();
"""

_EMBED_TRIGGER_SQL = """\
CREATE OR REPLACE FUNCTION nima_notify_embed_pending() RETURNS trigger AS $$
BEGIN
  IF NEW.embedding IS NULL AND COALESCE(NEW.is_ghost, 0) = 0 THEN
    IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND (OLD.embedding IS NOT NULL OR OLD.is_ghost IS DISTINCT FROM NEW.is_ghost)) THEN
      PERFORM pg_notify('nima_hub_embed', NEW.id::text);
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS nima_notify_embed_pending_trg ON public.memory_nodes;
CREATE TRIGGER nima_notify_embed_pending_trg
  AFTER INSERT OR UPDATE OF embedding, is_ghost ON public.memory_nodes
  FOR EACH ROW EXECUTE FUNCTION nima_notify_embed_pending();
"""

# Entity-resolution enqueue trigger + pg_trgm extension. Mirrors the DDL
# in nima_core/storage/pg_migrations/004_entity_resolution.sql so the
# trigger is present even if the migration has not yet been applied
# against the running cluster (matches the discipline used for the
# memory_nodes NOTIFY triggers above).
_ER_TRIGGER_SQL = """\
CREATE EXTENSION IF NOT EXISTS pg_trgm;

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
"""


def ensure_er_triggers() -> None:
    """Install (or replace) the entity-resolution enqueue trigger.

    Safe to call repeatedly. Skips silently if the ``entity_inventory``
    or ``entity_resolution_pairs`` tables are not yet present (i.e.
    migration 004 has not been applied) — a warning is logged so the
    operator can apply it, but hub startup does not abort.
    """
    from nima_core.federation.pg_storage import _PGConn

    try:
        with _PGConn() as conn:
            cur = conn.cursor()
            try:
                # Pre-flight: if the target tables are missing, skip
                # gracefully so the hub still starts. The ER worker will
                # also log + no-op when its claim query fails.
                cur.execute(
                    "SELECT to_regclass('public.entity_inventory'), "
                    "       to_regclass('public.entity_resolution_pairs')"
                )
                inv, pairs = cur.fetchone()
                if inv is None or pairs is None:
                    logger.warning(
                        "[pg-triggers] entity_inventory/entity_resolution_pairs "
                        "missing — skipping ER trigger install (apply migration 004)"
                    )
                    conn.rollback()
                    return
                cur.execute(_ER_TRIGGER_SQL)
                conn.commit()
                logger.info(
                    "[pg-triggers] ER enqueue trigger installed on entity_inventory"
                )
            except Exception as exc:
                conn.rollback()
                logger.error("[pg-triggers] failed to install ER trigger: %s", exc)
            finally:
                cur.close()
    except Exception as exc:
        logger.error(
            "[pg-triggers] could not obtain PG connection for ER DDL: %s", exc
        )


def ensure_notify_triggers() -> None:
    """Install (or replace) NOTIFY triggers on ``public.memory_nodes``.

    Idempotent: ``CREATE OR REPLACE FUNCTION`` and ``DROP TRIGGER IF EXISTS``
    mean repeated calls are safe. Uses a ``_PGConn`` pool connection since
    DDL does not require a dedicated connection — just a ``conn.commit()``
    after each statement block.

    Also installs the entity-resolution trigger via :func:`ensure_er_triggers`
    so server startup picks it up in one go.
    """
    from nima_core.federation.pg_storage import _PGConn

    try:
        with _PGConn() as conn:
            cur = conn.cursor()
            try:
                cur.execute(_NER_TRIGGER_SQL)
                cur.execute(_EMBED_TRIGGER_SQL)
                conn.commit()
                logger.info("[pg-triggers] NOTIFY triggers installed on memory_nodes")
            except Exception as exc:
                conn.rollback()
                logger.error("[pg-triggers] failed to install NOTIFY triggers: %s", exc)
            finally:
                cur.close()
    except Exception as exc:
        logger.error("[pg-triggers] could not obtain PG connection for DDL: %s", exc)

    # ER trigger is installed on a separate table; keep the call isolated
    # so a failure there does not poison memory_nodes trigger install.
    ensure_er_triggers()
