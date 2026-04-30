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
import time
from pathlib import Path
from typing import Optional, Tuple

from nima_core.federation.jwt import decode_jwt_unverified

logger = logging.getLogger(__name__)

_SYNC_INTERVAL = int(os.environ.get("NIMA_FEDERATION_SYNC_INTERVAL_SECS", "10"))
_HUB_URL = os.environ.get("NIMA_FEDERATION_HUB_URL", "")
_JWT_TOKEN: Optional[str] = None


def _token_needs_refresh(token: Optional[str], window_secs: int) -> bool:
    """Decide whether the current JWT should be rotated preemptively.

    Decodes the payload WITHOUT verifying the signature (the leaf is
    just reading its own token to check expiry — the hub re-verifies
    on every request). Returns True only when we can read an
    integer ``exp`` claim AND it is within ``window_secs`` of now.

    A missing token, malformed token, or exp-less payload returns
    False — proactive refresh is purely an optimization, and the
    reactive 401 → refresh path inside the push/pull phases still
    handles real expiry regardless. Being conservative here avoids
    burning a refresh round trip on tokens we can't reason about
    (including the short string stubs used by unit tests).
    """
    if not token:
        return False
    try:
        payload = decode_jwt_unverified(token)
    except Exception:
        return False
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)):
        return False
    return time.time() + window_secs >= float(exp)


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
) -> Tuple[int, int]:
    """Insert/repair pulled memories into the local memory_nodes table.

    Returns ``(inserted, updated)``:
      * ``inserted`` — fresh rows the leaf had never seen.
      * ``updated`` — rows the leaf already had, repaired in place via
        UPSERT (typically replays that fill in who/layer for rows
        ingested before the federation round-trip preserved them).

    Uses UPSERT against the ``(origin_node, origin_local_id)`` index
    so re-pulls heal stale who/layer columns instead of silently
    skipping the row. ``INSERT OR IGNORE`` was the previous behavior
    and left those rows broken forever; see the inline note on the
    statement for why we keep COALESCE on the UPDATE branch.

    Skips any row whose ``origin_node`` matches ``local_node_id`` as a
    belt-and-suspenders check (the hub already filters these out, but
    the leaf shouldn't rely on hub filtering for its own correctness).
    """
    inserted = 0
    updated = 0
    for m in memories:
        origin_node = m.get("origin_node") or hub_url
        if origin_node == local_node_id:
            continue
        # Check existence first so we can report insert vs update
        # accurately. Federation pulls are batched on a cron, not on
        # the hot request path, so the extra SELECT per row is fine.
        existing = conn.execute(
            "SELECT 1 FROM memory_nodes "
            "WHERE origin_node = ? AND origin_local_id = ? LIMIT 1",
            (origin_node, int(m["hub_memory_id"])),
        ).fetchone()
        # The hub-pulled payload carries the original author in `who`. Earlier
        # versions of this insert dropped that column, leaving every federated
        # row with empty `who` and breaking cross-bot author attribution at
        # retrieval time. Include `who` (and `layer` while we're here — same
        # class of dropped-on-pull bug) so the leaf-side row matches what the
        # hub actually stored.
        # UPSERT (not INSERT OR IGNORE) so historical leaf rows that
        # were ingested before this PR — and therefore have empty
        # who/layer — get repaired the next time federation pulls them.
        # Using IGNORE would advance the cursor past those rows
        # forever and leave them broken with no recovery path short of
        # a manual SQL fix on every leaf. The COALESCE on update keeps
        # already-good values when the hub returns NULL (defensive
        # against partial-deploy hub-side missing the round-trip fix).
        cur = conn.execute(
            "INSERT INTO memory_nodes "
            "(namespace, text, created_at, origin_node, origin_local_id, "
            " federation_sync_status, who, layer) "
            "VALUES (?, ?, ?, ?, ?, 'synced', ?, ?) "
            "ON CONFLICT(origin_node, origin_local_id) "
            "WHERE origin_node IS NOT NULL AND origin_local_id IS NOT NULL "
            "DO UPDATE SET "
            "  namespace = excluded.namespace, "
            "  text = excluded.text, "
            "  created_at = COALESCE(excluded.created_at, memory_nodes.created_at), "
            "  federation_sync_status = 'synced', "
            "  who = COALESCE(excluded.who, memory_nodes.who), "
            "  layer = COALESCE(excluded.layer, memory_nodes.layer)",
            (
                m.get("namespace"),
                m.get("text"),
                m.get("created_at"),
                origin_node,
                int(m["hub_memory_id"]),
                m.get("who"),
                m.get("layer"),
            ),
        )
        if cur.rowcount > 0:
            if existing:
                updated += 1
            else:
                inserted += 1
    return inserted, updated


async def _refresh_token(
    hub_url: str,
    current_token: str,
    *,
    client=None,
) -> Optional[str]:
    """Call /federation/token/refresh and return the new JWT, or None on failure.

    If ``client`` is provided (typically the per-iteration
    ``httpx.AsyncClient`` shared between push + pull), reuse it to
    avoid opening a second connection. Otherwise fall back to a
    short-lived one — keeps the helper usable from call sites that
    don't already own a client.
    """
    import httpx

    async def _do_refresh(c) -> Optional[str]:
        resp = await c.post(
            f"{hub_url}/federation/token/refresh",
            headers={"Authorization": f"Bearer {current_token}"},
            json={},
        )
        if resp.status_code == 200:
            return resp.json().get("jwt")
        return None

    try:
        if client is not None:
            return await _do_refresh(client)
        async with httpx.AsyncClient(timeout=5.0) as fresh_client:
            return await _do_refresh(fresh_client)
    except Exception as exc:
        logger.debug("[sync_daemon] token refresh failed: %s", exc)
        return None


async def _push_row(
    client,
    hub_url: str,
    token: str,
    row: tuple,
) -> Optional[int]:
    """Push a single memory row to the hub. Returns hub_memory_id or raises.

    Accepts both the legacy 5-column tuple and the extended 7-column tuple
    that includes ``who`` and ``layer``. A leaf running new code against
    a hub still on the old request schema (or vice versa) doesn't crash;
    the missing fields just default to None on the wire.
    """
    if len(row) >= 7:
        row_id, namespace, text, created_at, embedding, who, layer = row[:7]
    else:
        row_id, namespace, text, created_at, embedding = row[:5]
        who, layer = None, None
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
            # Without these on the push side, the hub stores them as
            # NULL and other leaves pull rows back with empty `who` —
            # fixing the pull-side INSERT alone leaves new federated
            # rows broken on day one.
            "who": who,
            "layer": layer,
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
    from nima_core.config import (
        NIMA_DB_PATH,
        NIMA_FEDERATION_JWT_REFRESH_WINDOW_SECS,
    )
    import httpx  # hoisted out of the per-iteration inner scope

    hub_url = _HUB_URL
    local_node_id = os.environ.get("NIMA_FEDERATION_NODE_ID", "")

    # Bootstrap: load the JWT written by scripts/federation_provision_leaf.py
    # if we don't already have one in memory. Without this, a freshly
    # provisioned leaf starts with _JWT_TOKEN=None and every push/pull
    # phase below short-circuits on the `if _JWT_TOKEN:` /
    # `if not _JWT_TOKEN:` guards — sync would be silently inert.
    if _JWT_TOKEN is None:
        jwt_path = Path(
            os.environ.get(
                "NIMA_FEDERATION_KEY_PATH",
                os.path.expanduser("~/.nima/federation/hub.key"),
            )
        ).expanduser().with_suffix(".jwt")
        try:
            if jwt_path.exists():
                token = jwt_path.read_text(encoding="utf-8").strip()
                if token:
                    _JWT_TOKEN = token
                    logger.info(
                        "[sync_daemon] loaded initial JWT from %s", jwt_path
                    )
        except (OSError, UnicodeDecodeError) as exc:
            # UnicodeDecodeError surfaces if the .jwt file is corrupted
            # mid-write or was written under a different encoding —
            # OSError alone would miss it. Either way the daemon
            # continues with _JWT_TOKEN=None and the reactive
            # 401→refresh path takes over on the next sync iteration.
            logger.warning(
                "[sync_daemon] could not read JWT file %s: %s", jwt_path, exc
            )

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
                        # Proactive JWT refresh. If the current token
                        # expires within
                        # NIMA_FEDERATION_JWT_REFRESH_WINDOW_SECS (default
                        # 300), rotate BEFORE push/pull fire — reusing the
                        # per-iteration client so the refresh and the
                        # subsequent push/pull all share a single TCP
                        # connection. The reactive 401 → refresh path is
                        # still in place as a fallback for clock skew or
                        # surprise revocations.
                        if _JWT_TOKEN and _token_needs_refresh(
                            _JWT_TOKEN, NIMA_FEDERATION_JWT_REFRESH_WINDOW_SECS
                        ):
                            new_token = await _refresh_token(
                                hub_url, _JWT_TOKEN, client=client
                            )
                            if new_token:
                                _JWT_TOKEN = new_token
                                logger.debug(
                                    "[sync_daemon] proactive JWT refresh ok"
                                )
                            else:
                                logger.debug(
                                    "[sync_daemon] proactive JWT refresh "
                                    "failed; push/pull will fall back to "
                                    "reactive 401 path"
                                )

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

    # Re-queue failed rows whose backoff window has elapsed and whose
    # retry count hasn't exceeded the cap. Rows past the cap stay in
    # 'failed' terminally so they stop consuming push attempts — the
    # operator can inspect federation_last_error and either reset them
    # manually or leave them dead-lettered.
    now_ms = int(time.time() * 1000)
    conn.execute(
        "UPDATE memory_nodes SET federation_sync_status='pending' "
        "WHERE federation_sync_status='failed' "
        "  AND federation_retry_count < 10 "
        "  AND federation_next_retry_at <= ?",
        (now_ms,),
    )
    conn.commit()

    rows = conn.execute(
        "SELECT id, namespace, text, created_at, embedding, who, layer "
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
                new_token = await _refresh_token(
                    hub_url, _JWT_TOKEN, client=client
                )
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
            # Exponential backoff: 30s, 60s, 120s, ... capped at 1 hour.
            # Record the last error (truncated) so operators can diagnose
            # a persistently-failing row without re-enabling DEBUG logs.
            retry_count_row = conn.execute(
                "SELECT federation_retry_count FROM memory_nodes WHERE id=?",
                (row_id,),
            ).fetchone()
            retry_count = (
                (retry_count_row[0] or 0) + 1 if retry_count_row else 1
            )
            backoff_ms = min(30_000 * (2 ** (retry_count - 1)), 3_600_000)
            next_retry_at = int(time.time() * 1000) + backoff_ms
            conn.execute(
                "UPDATE memory_nodes "
                "SET federation_sync_status='failed', "
                "    federation_retry_count=?, "
                "    federation_next_retry_at=?, "
                "    federation_last_error=? "
                "WHERE id=?",
                (retry_count, next_retry_at, str(exc)[:500], row_id),
            )
            conn.commit()
            logger.debug(
                "[sync_daemon] push failed for row %d (retry %d, next in %dms): %s",
                row_id, retry_count, backoff_ms, exc,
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
                new_token = await _refresh_token(
                    hub_url, _JWT_TOKEN, client=client
                )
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
            inserted, updated = _apply_pulled_memories(
                conn, hub_url, memories, local_node_id
            )
            next_cursor = payload.get("next_cursor", cursor)
            _write_pull_cursor(conn, hub_url, int(next_cursor))
            conn.commit()
            logger.info(
                "[sync_daemon] pulled %d memories from hub "
                "(%d new inserts, %d repairs), cursor %d -> %d",
                len(memories), inserted, updated, cursor, next_cursor,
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
