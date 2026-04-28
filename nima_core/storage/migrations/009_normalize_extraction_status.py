"""009 — Normalize extraction_status 'enriched' → 'done'.

Older code wrote 'enriched' as the terminal extraction_status value.
Current code writes 'done' (ExtractionStatus.DONE). This migration
collapses legacy rows so the enrichment worker scan can use a simple
!= 'done' check instead of NOT IN ('done', 'enriched').
"""


def migrate(nima_db_path: str, dry_run: bool = False) -> dict:
    from contextlib import closing
    from nima_core.storage.open import open_nima_db

    with closing(open_nima_db(nima_db_path)) as conn:
        cur = conn.execute(
            "SELECT COUNT(*) FROM memory_nodes WHERE extraction_status = 'enriched'"
        )
        count = cur.fetchone()[0]
        if dry_run:
            return {"migrated": 0, "would_migrate": count}
        conn.execute(
            "UPDATE memory_nodes SET extraction_status = 'done' "
            "WHERE extraction_status = 'enriched'"
        )
        conn.commit()
    return {"migrated": count}
