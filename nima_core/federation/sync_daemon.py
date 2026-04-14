"""Federation sync daemon — push pending rows and pull new hub memories.

Background asyncio worker that runs on leaf nodes.

Push phase: pushes rows with federation_sync_status='pending' to the
hub, marks them 'synced' on success or 'failed' on error, and retries
failed rows on the next loop.

Pull phase (PR6): reads the leaf's per-hub cursor from the
federation_pull_cursor table, calls /federation/pull with
{cursor, limit}, and writes the returned memories into the local
memory_nodes table with origin_node set. INSERT OR IGNORE via the
unique (origin_node, origin_local_id) index from PR4 makes re-pulls
idempotent. The cursor advances to the max id the leaf successfully
wrote, so the next loop picks up from there.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)

_SYNC_INTERVAL = int(os.environ.get("NIMA_FEDERATION_SYNC_INTERVAL_SECS", "10"))
_HUB_URL = os.environ.get("NIMA_FEDERATION_HUB_URL", "")
_JWT_TOKEN: Optional[str] = None


_PULL_BATCH_LIMIT = int(os.environ.get("NIMA_FEDERATION_PULL_LIMIT", "100"))


def _read_pull_cursor(conn, hub_url: str) -> int:
    """Return the last hub_memory_id this leaf has ingested from `hub_url`."""
    row = conn.execute(
        "SELECT last_hub_id FROM federation_pull_cursor WHERE hub_url = ?",
        (hub_url,),
    ).fetchone()
    return int(row[0]) if row else 0


def _write_pull_cursor(conn, hub_url: str, last_hub_id: int) -> None:
    import time as _t
    conn.execute(
        "INSERT INTO federation_pull_cursor (hub_url, last_hub_id, updated_at) "
        "VALUES (?, ?, ?) "
        "ON CONFLICT(hub_url) DO UPDATE SET "
        "last_hub_id = excluded.last_hub_id, "
        "updated_at = excluded.updated_at",
        (hub_url, last_hub_id, int(_t.time())),
    )


async def _pull_from_hub(
    client, hub_url: str, token: str, cursor: int, limit: int
) -> dict:
    """Call POST /federation/pull and return the parsed JSON body.

    Always returns a ``dict`` on success. HTTP and network errors are
    surfaced by ``raise_for_status`` / the underlying ``httpx`` client
    and propagate to the caller as exceptions (including 401 so the
    outer loop can decide whether to refresh the JWT).
    """
    resp = await client.post(
        f"{hub_url}/federation/pull",
        headers={"Authorization": f"Bearer {token}"},
        json={"cursor": cursor, "limit": limit},
    )
    resp.raise_for_status()
    return resp.json()


def _apply_pulled_memories(
    conn, hub_url: str, memories: list, local_node_id: str
) -> int:
    """Insert pulled memories into the local memory_nodes table.

    Returns the count of rows actually inserted. Uses INSERT OR IGNORE
    against the unique (origin_node, origin_local_id) index from PR4
    so re-pulls are no-ops. Skips any row whose ``origin_node``
    matches ``local_node_id`` as a belt-and-suspenders check (the hub
    already filters these out, but the leaf shouldn't rely on hub
    filtering for its own correctness).
    """
    inserted = 0
    for m in memories:
        origin_node = m.get("origin_node") or hub_url
        if origin_node == local_node_id:
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO memory_nodes "
            "(namespace, text, created_at, origin_node, origin_local_id, "
            " federation_sync_status) "
            "VALUES (?, ?, ?, ?, ?, 'synced')",
            (
                m.get("namespace"),
                m.get("text"),
                m.get("created_at"),
                origin_node,
                int(m["hub_memory_id"]),
            ),
        )
        if cur.rowcount > 0:
            inserted += 1
    return inserted


async def _refresh_token(hub_url: str, current_token: str) -> Optional[str]:
    """Call /federation/token/refresh and return the new JWT, or None on failure."""
    try:
        import httpx
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(
                f"{hub_url}/federation/token/refresh",
                headers={"Authorization": f"Bearer {current_token}"},
                json={},
            )
            if resp.status_code == 200:
                return resp.json().get("jwt")
    except Exception as exc:
        logger.debug("[sync_daemon] token refresh failed: %s", exc)
    return None


async def _push_row(
    client,
    hub_url: str,
    token: str,
    row: tuple,
) -> Optional[int]:
    """Push a single memory row to the hub. Returns hub_memory_id or raises."""
    row_id, namespace, text, created_at, embedding = row
    embedding_b64 = base64.b64encode(embedding).decode() if embedding else ""
    resp = await client.post(
        f"{hub_url}/federation/ingest",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "memory_id_local": row_id,
            "user_id": namespace,
            "namespace": namespace,
            "text": text,
            "embedding_b64": embedding_b64,
            "created_at": created_at,
        },
    )
    resp.raise_for_status()
    payload = resp.json()
    hub_memory_id = payload.get("hub_memory_id")
    if not isinstance(hub_memory_id, int):
        # A 200 with a missing/malformed hub_memory_id would otherwise mark
        # the row as synced with a null remote id, dropping it from retry
        # while leaving no valid mapping. Treat it as a push failure.
        raise ValueError(
            f"hub returned invalid hub_memory_id={hub_memory_id!r}"
        )
    return hub_memory_id


async def _sync_daemon_loop(stop_event: asyncio.Event) -> None:
    """Push pending rows to hub, pull new hub memories back, retry failed rows.

    Stops cleanly when stop_event is set.

    PR6 review follow-up: the push and pull phases now share a single
    ``httpx.AsyncClient`` and a single DB connection per iteration, and
    the whole federation body is gated on ``hub_url`` so a missing
    ``NIMA_FEDERATION_HUB_URL`` no longer tries to pull with an empty
    URL. ``import httpx`` and ``local_node_id`` are hoisted out of the
    loop.
    """
    global _JWT_TOKEN

    from nima_core.storage.unified_db import get_unified_conn
    from nima_core.config import NIMA_DB_PATH
    import httpx  # hoisted out of the per-iteration inner scope

    hub_url = _HUB_URL
    local_node_id = os.environ.get("NIMA_FEDERATION_NODE_ID", "")

    while not stop_event.is_set():
        try:
            if not hub_url:
                logger.debug(
                    "[sync_daemon] NIMA_FEDERATION_HUB_URL not set, skipping"
                )
            else:
                conn = get_unified_conn(str(NIMA_DB_PATH))
                try:
                    async with httpx.AsyncClient(timeout=10.0) as client:
                        await _run_push_phase(conn, client, hub_url)
                        if _JWT_TOKEN:
                            await _run_pull_phase(
                                conn, client, hub_url, local_node_id
                            )
                finally:
                    conn.close()

        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.debug("[sync_daemon] loop error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=_SYNC_INTERVAL)
        except asyncio.TimeoutError:
            pass


async def _run_push_phase(conn, client, hub_url: str) -> None:
    """Push pending rows to the hub using the shared conn + client."""
    global _JWT_TOKEN

    # Re-queue failed rows for retry (simple retry, no backoff in v1)
    conn.execute(
        "UPDATE memory_nodes SET federation_sync_status='pending' "
        "WHERE federation_sync_status='failed'"
    )
    conn.commit()

    rows = conn.execute(
        "SELECT id, namespace, text, created_at, embedding "
        "FROM memory_nodes "
        "WHERE federation_sync_status='pending' "
        "LIMIT 100"
    ).fetchall()

    if not rows or not _JWT_TOKEN:
        return

    for row in rows:
        row_id = row[0]
        try:
            hub_memory_id = await _push_row(
                client, hub_url, _JWT_TOKEN, row
            )
            conn.execute(
                "UPDATE memory_nodes "
                "SET federation_sync_status='synced', hub_memory_id=? "
                "WHERE id=?",
                (hub_memory_id, row_id),
            )
            conn.commit()
        except Exception as exc:
            status_code = getattr(
                getattr(exc, "response", None), "status_code", None
            )
            if status_code == 401:
                new_token = await _refresh_token(hub_url, _JWT_TOKEN)
                if new_token:
                    _JWT_TOKEN = new_token
                    try:
                        hub_memory_id = await _push_row(
                            client, hub_url, _JWT_TOKEN, row
                        )
                        conn.execute(
                            "UPDATE memory_nodes "
                            "SET federation_sync_status='synced', hub_memory_id=? "
                            "WHERE id=?",
                            (hub_memory_id, row_id),
                        )
                        conn.commit()
                        continue
                    except Exception:
                        pass
                else:
                    logger.debug(
                        "[sync_daemon] token refresh failed, retrying next loop"
                    )
            conn.execute(
                "UPDATE memory_nodes "
                "SET federation_sync_status='failed' "
                "WHERE id=?",
                (row_id,),
            )
            conn.commit()
            logger.debug(
                "[sync_daemon] push failed for row %d: %s", row_id, exc
            )


async def _run_pull_phase(
    conn, client, hub_url: str, local_node_id: str
) -> None:
    """Ask the hub for memories beyond our cursor and write them locally."""
    global _JWT_TOKEN
    import httpx

    cursor = _read_pull_cursor(conn, hub_url)
    try:
        try:
            payload = await _pull_from_hub(
                client, hub_url, _JWT_TOKEN, cursor, _PULL_BATCH_LIMIT,
            )
        except Exception as exc:
            status_code = getattr(
                getattr(exc, "response", None), "status_code", None,
            )
            if status_code == 401:
                new_token = await _refresh_token(hub_url, _JWT_TOKEN)
                if new_token:
                    _JWT_TOKEN = new_token
                    payload = await _pull_from_hub(
                        client, hub_url, _JWT_TOKEN, cursor, _PULL_BATCH_LIMIT,
                    )
                else:
                    raise
            else:
                raise

        memories = payload.get("memories", [])
        if memories:
            inserted = _apply_pulled_memories(
                conn, hub_url, memories, local_node_id
            )
            next_cursor = payload.get("next_cursor", cursor)
            _write_pull_cursor(conn, hub_url, int(next_cursor))
            conn.commit()
            logger.info(
                "[sync_daemon] pulled %d memories from hub "
                "(%d new inserts), cursor %d -> %d",
                len(memories), inserted, cursor, next_cursor,
            )
        else:
            logger.debug(
                "[sync_daemon] pull: no new memories beyond cursor %d",
                cursor,
            )
    except httpx.RequestError as exc:
        # Network / timeout — expected intermittent failure, log at debug.
        logger.debug(
            "[sync_daemon] pull network error for hub %s at cursor %d: %r",
            hub_url, cursor, exc,
        )
    except httpx.HTTPStatusError as exc:
        # HTTP 4xx/5xx — more serious, warn with context so a
        # persistent auth/permission issue is visible in the logs.
        logger.warning(
            "[sync_daemon] pull HTTP error for hub %s at cursor %d: "
            "status=%s detail=%r",
            hub_url, cursor,
            getattr(exc.response, "status_code", "?"),
            getattr(exc.response, "text", "")[:200],
        )
