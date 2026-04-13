"""Hub-backed namespace resolver cache for NIMA federation.

Wraps the existing local namespace_resolver with a 5-minute TTL cache
and an optional hub-backed refresh path. Fail-closed: any hub failure
falls back to local resolution.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, FrozenSet, Iterable, Optional, Set, Tuple

logger = logging.getLogger(__name__)

_CACHE_TTL = 300  # 5 minutes
_CACHE_MAX = 1000

# Cache stores frozensets so callers can't mutate the cached authorization
# set; _cache_get returns a fresh mutable copy for downstream use.
_cache: Dict[str, Tuple[float, FrozenSet[str]]] = {}


def _cache_get(user_id: str) -> Optional[Set[str]]:
    entry = _cache.get(user_id)
    if entry is None:
        return None
    ts, namespaces = entry
    if time.time() - ts > _CACHE_TTL:
        del _cache[user_id]
        return None
    return set(namespaces)


def _cache_set(user_id: str, namespaces: Iterable[str]) -> None:
    if len(_cache) >= _CACHE_MAX and user_id not in _cache:
        # Evict the oldest entry by timestamp
        oldest = min(_cache.items(), key=lambda kv: kv[1][0])
        del _cache[oldest[0]]
    _cache[user_id] = (time.time(), frozenset(namespaces))


async def resolve_read_namespaces_with_cache(
    user_id: str,
    hub_url: Optional[str] = None,
    jwt_token: Optional[str] = None,
    local_conn: Optional[Any] = None,
) -> Set[str]:
    """Return the set of namespaces a user can read.

    If hub_url and jwt_token are provided, attempt hub-backed cache refresh
    (TTL 5 min). If the hub is unreachable / returns 4xx / times out, fall
    back to local resolver (fail-closed: return {user_id} + local group
    memberships).

    If local_conn is provided, use it for the local fallback query.
    """
    cached = _cache_get(user_id)
    if cached is not None:
        return cached

    if hub_url and jwt_token:
        try:
            import httpx
            async with httpx.AsyncClient(timeout=3.0) as client:
                resp = await client.get(
                    f"{hub_url}/federation/groups",
                    headers={"Authorization": f"Bearer {jwt_token}"},
                )
                resp.raise_for_status()
                data = resp.json()
                groups: list = data.get("groups", [])
                namespaces: Set[str] = {user_id} | set(groups)
                _cache_set(user_id, namespaces)
                return namespaces
        except Exception as exc:
            logger.debug(
                "[resolver] hub %s unreachable for %r, falling back to local: %s",
                hub_url, user_id, exc,
            )

    # Local fallback (fail-closed). Do NOT cache the degraded result so the
    # next request retries the hub instead of serving stale local-only data
    # for the full TTL window.
    from nima_core.mcp_server.namespace_resolver import resolve_read_namespaces
    return resolve_read_namespaces(user_id, conn=local_conn)
