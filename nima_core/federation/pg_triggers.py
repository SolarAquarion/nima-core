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


def ensure_notify_triggers() -> None:
    """Install (or replace) NOTIFY triggers on ``public.memory_nodes``.

    Idempotent: ``CREATE OR REPLACE FUNCTION`` and ``DROP TRIGGER IF EXISTS``
    mean repeated calls are safe. Uses a ``_PGConn`` pool connection since
    DDL does not require a dedicated connection — just a ``conn.commit()``
    after each statement block.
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
