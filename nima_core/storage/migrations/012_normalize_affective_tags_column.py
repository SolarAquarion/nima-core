"""012 — Rename memory_affective_tags.captured_at → created_at.

All other NIMA tables use created_at. memory_affective_tags was originally
created with created_at but the DDL drifted to captured_at in a later edit.
This migration reconciles the live DB so store_memory_affective_tag works.

Safe to run on DBs that already have created_at (the column rename is
skipped via PRAGMA check).
"""


def migrate(nima_db_path: str, dry_run: bool = False) -> dict:
    from contextlib import closing
    from nima_core.storage.open import open_nima_db

    with closing(open_nima_db(nima_db_path)) as conn:
        cols = [
            r[1] for r in
            conn.execute("PRAGMA table_info(memory_affective_tags)").fetchall()
        ]
        if "captured_at" not in cols:
            return {"skipped": "already_migrated_or_not_present"}
        if dry_run:
            return {"would_rename": "captured_at → created_at"}
        conn.execute(
            "ALTER TABLE memory_affective_tags RENAME COLUMN captured_at TO created_at"
        )
        conn.commit()
    return {"renamed": "captured_at → created_at"}
