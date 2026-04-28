"""010 — Migrate lilu namespace → pinky.

All 745 lilu rows in this db are Pinky's sessions written under the wrong
namespace (OpenClaw plugin was previously misconfigured with identityName:lilu).
Renaming namespace to pinky so they participate in pinky's retrieval pool.
"""


def migrate(nima_db_path: str, dry_run: bool = False) -> dict:
    from contextlib import closing
    from nima_core.storage.open import open_nima_db

    with closing(open_nima_db(nima_db_path)) as conn:
        cur = conn.execute(
            "SELECT COUNT(*) FROM memory_nodes WHERE namespace = 'lilu'"
        )
        count = cur.fetchone()[0]
        if dry_run:
            return {"migrated": 0, "would_migrate": count}
        conn.execute(
            "UPDATE memory_nodes SET namespace = 'pinky' WHERE namespace = 'lilu'"
        )
        conn.commit()
    return {"migrated": count}
