"""Namespace resolution for fail-closed multi-tenant retrieval.

This module is the single primitive that connects "the caller's
identity" to "the set of namespaces they're authorized to read."
It's load-bearing for two things:

1. **PR2a single-user/group fail-closed retrieval.** Every
   SQL-issuing retriever takes `namespaces: Set[str]` as a
   required argument. The resolver builds that set from the
   caller's `user_id` plus any groups the user belongs to in
   the local `user_groups` table.

2. **Federation (RFC §6, PR4).** Each leaf node's local
   `user_groups` table is a cached snapshot of the hub's
   authoritative table. The hub re-authorizes every
   `/federation/retrieve` call against its own copy of the same
   schema. The wire format is identical to the local SQL: a set
   of namespace strings used as `WHERE mn.namespace IN (...)`.

The admin sentinel `NAMESPACE_ADMIN_ALL = "__all__"` is a
**reserved** namespace string. The PR2a `/memorize` guard
(added in PR2b) rejects writes with `user_id == "__all__"` so
no real user can squat on the admin label. When this string
appears in the resolver's output set, every SQL-issuing
retriever short-circuits its namespace filter and returns
results across the whole corpus.
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Set

logger = logging.getLogger(__name__)

# Reserved sentinel for admin-style cross-namespace access. Real
# users cannot have this as their user_id (enforced by /memorize).
NAMESPACE_ADMIN_ALL = "__all__"


def resolve_read_namespaces(
    user_id: str,
    conn: Optional[Any] = None,
) -> Set[str]:
    """Return the set of namespaces a user is authorized to read from.

    For v1 (single-user, empty `user_groups` table) this returns
    `{user_id}` — a one-element set equivalent to single-user
    behavior. As soon as a row is added to `user_groups` mapping
    `user_id` to one or more `group_namespace` values, those
    groups join the set and the user gains read access to
    memories tagged with those group namespaces.

    Args:
        user_id: The caller's namespace identifier.
        conn: Optional open SQLite connection. If None, the
              function opens its own short-lived connection via
              `get_unified_conn()`. Pass an existing conn from a
              FastAPI request handler to avoid the connection
              overhead on hot paths.

    Returns:
        Set of namespace strings, always containing at least
        `{user_id}` unless `user_id` is empty/None (in which
        case the caller is unauthenticated and we return an
        empty set, which the retriever treats as a hard error).

    Notes:
        - The admin sentinel `NAMESPACE_ADMIN_ALL` is NEVER
          returned by this function for normal users — admin
          access is granted by the API layer constructing
          `{NAMESPACE_ADMIN_ALL}` directly, not by membership.
        - Errors during the `user_groups` lookup (e.g. table
          missing on a fresh DB) degrade to `{user_id}` only.
          The user always sees their own memories even if the
          group lookup is broken.
    """
    if not user_id or not str(user_id).strip():
        return set()

    user_id = str(user_id).strip()
    namespaces: Set[str] = {user_id}

    own_conn = False
    try:
        if conn is None:
            from nima_core.storage.unified_db import get_unified_conn
            conn = get_unified_conn()
            own_conn = True

        try:
            rows = conn.execute(
                "SELECT group_namespace FROM user_groups WHERE user_id = ?",
                (user_id,),
            ).fetchall()
            for row in rows:
                group_ns = row[0]
                if group_ns and isinstance(group_ns, str):
                    namespaces.add(group_ns)
        except Exception as exc:
            # user_groups table may not exist on a stale DB or in
            # a freshly-init'd test env. Soft-fail to single-user
            # behavior — the caller still sees their own memories.
            logger.debug(
                "[namespace_resolver] user_groups lookup failed for %r: %s",
                user_id, exc,
            )
    finally:
        if own_conn and conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    return namespaces


__all__ = [
    "NAMESPACE_ADMIN_ALL",
    "resolve_read_namespaces",
]
