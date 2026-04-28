"""011 — Set up multi-agent user_groups for shared memory pool.

Grants bidirectional cross-namespace read access between pinky and claude-code
so both agents retrieve from the full shared pool via resolve_read_namespaces.

Additional agents can be added with the same pattern:
  INSERT OR IGNORE INTO user_groups (user_id, group_namespace, role, joined_at)
  VALUES ('new-agent', 'pinky', 'member', datetime('now')),
         ('pinky', 'new-agent', 'member', datetime('now'));
"""

_GRANTS = [
    # pinky can read claude-code's memories
    ("pinky", "claude-code"),
    # claude-code can read pinky's memories
    ("claude-code", "pinky"),
]


def migrate(nima_db_path: str, dry_run: bool = False) -> dict:
    from contextlib import closing
    from nima_core.storage.open import open_nima_db

    with closing(open_nima_db(nima_db_path)) as conn:
        existing = {
            (row[0], row[1])
            for row in conn.execute(
                "SELECT user_id, group_namespace FROM user_groups"
            ).fetchall()
        }
        to_add = [g for g in _GRANTS if g not in existing]
        if dry_run:
            return {"added": 0, "would_add": len(to_add), "grants": to_add}
        for user_id, group_ns in to_add:
            conn.execute(
                "INSERT OR IGNORE INTO user_groups "
                "(user_id, group_namespace, role, joined_at) "
                "VALUES (?, ?, 'member', datetime('now'))",
                (user_id, group_ns),
            )
        conn.commit()
    return {"added": len(to_add), "grants": to_add}
