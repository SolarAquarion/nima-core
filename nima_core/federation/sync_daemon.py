"""Federation sync daemon — push pending memory rows to hub.

Background asyncio worker that runs on leaf nodes. Pushes rows with
federation_sync_status='pending' to the hub, marks them 'synced' on
success or 'failed' on error, and retries failed rows on the next loop.

Pull path is deferred to PR6.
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
    """Push pending rows to hub, pull updates back (stub), retry failed rows.

    Stops cleanly when stop_event is set.
    """
    global _JWT_TOKEN

    from nima_core.storage.unified_db import get_unified_conn
    from nima_core.config import NIMA_DB_PATH

    hub_url = _HUB_URL

    while not stop_event.is_set():
        try:
            if not hub_url:
                logger.debug("[sync_daemon] NIMA_FEDERATION_HUB_URL not set, skipping")
            else:
                conn = get_unified_conn(str(NIMA_DB_PATH))
                try:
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

                    if rows and _JWT_TOKEN:
                        import httpx
                        async with httpx.AsyncClient(timeout=10.0) as client:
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
                finally:
                    conn.close()

            # Pull path deferred to PR6
            logger.debug("[sync_daemon] pull deferred to PR6")

        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.debug("[sync_daemon] loop error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=_SYNC_INTERVAL)
        except asyncio.TimeoutError:
            pass
