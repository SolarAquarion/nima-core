"""CI regression guard — forbid raw sqlite3.connect outside the storage helper.

Every writer to nima.db must route through ``open_nima_db`` (or
``get_unified_conn``, its internal engine) so safety pragmas and the
checkpoint-on-close wrapper are applied uniformly. A raw
``sqlite3.connect(…)`` silently bypasses all of that and is the
single biggest corruption surface in the repo.

This test scans every ``*.py`` file under the repo and fails if it
finds a raw call outside:

  * ``ALLOWED`` — the storage layer itself (where the one legitimate
    raw call lives) and ephemeral test fixtures that build their
    own throwaway databases.
  * ``MIGRATION_PENDING`` — scripts already identified in the
    db-hardening spec that have not been mechanically migrated to
    ``open_nima_db`` yet. Each entry is tech debt. The follow-up
    Tier 1.5 PR clears this list to zero; a new entry landing here
    is a regression and must be fixed before merge.

When an entry is migrated, REMOVE it from ``MIGRATION_PENDING``.
When all entries are gone, delete ``MIGRATION_PENDING`` entirely —
the codebase is then fully hardened and any future raw
``sqlite3.connect`` is a hard test failure.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Set

REPO_ROOT = Path(__file__).resolve().parents[2]

# Files that legitimately need raw sqlite3.connect on the nima.db path.
# Keep this short.
ALLOWED: Set[str] = {
    # The hardened entry point itself opens readonly conns via stdlib.
    "nima_core/storage/open.py",
    # The underlying engine opens the real sqlean/sqlite connection.
    "nima_core/storage/unified_db.py",
    # db_health_monitor uses its own stdlib connection intentionally
    # so the background quick_check thread never contends with the
    # schema-init cache or extension loading on the request path.
    "nima_core/storage/db_health_monitor.py",
    # Initial bootstrap before open_nima_db exists on a fresh install.
    "scripts/init_db.py",
    # Migration engine — manages its own transactional connections
    # that must not be checkpoint-wrapped mid-schema change.
    "nima_core/storage/migrations/manager.py",
    "nima_core/storage/migrations/executor.py",
    "nima_core/storage/migrations/002_dedup_entities.py",
    "nima_core/storage/migrations/nima_runner.py",
    # API server has one BEGIN IMMEDIATE probe path that intentionally
    # uses stdlib to detect concurrent writers — swapping it for
    # open_nima_db would defeat the detection.
    "nima_core/api/server.py",
    # Backup script — verifies the freshly written snapshot file,
    # not nima.db itself. Integrity-check on an offline file has no
    # use for WAL/mmap pragmas.
    "scripts/ops/backup_nima_db.py",
    # In-memory :memory: database, not nima.db.
    "nima_core/embeddings.py",
    # Test fixtures: ephemeral databases created only for a single
    # test run — they don't represent production writers.
    "tests/api/conftest.py",
}

# Files that open a DIFFERENT SQLite file (precog.db, dream DB, etc.)
# rather than nima.db. The write-safety invariant applies per-DB and
# these subsystems have their own open/checkpoint policies.
NON_NIMA_DB: Set[str] = {
    "nima_core/precognition/__main__.py",        # precog_db_path
    "nima_core/dream/somni_consolidator.py",     # dream DB
    "nima_core/dream/db_operations.py",          # dream DB
    "nima_core/dream/uncertainty_scorer.py",     # dream DB
}

# Scripts identified by the db-hardening audit that still use raw
# sqlite3.connect. Mechanical follow-up work — see spec. Remove
# entries as each script is migrated; when the set is empty, delete
# MIGRATION_PENDING entirely.
MIGRATION_PENDING: Set[str] = {
    # ── ops ────────────────────────────────────────────────────────
    "scripts/ops/repair_nima_db.py",
    "scripts/ops/repair_ner_log.py",
    "scripts/ops/backfill_memory_kernels.py",
    # ── backfills ──────────────────────────────────────────────────
    "scripts/backfill_embeddings.py",
    "scripts/backfill_workspace_path.py",
    "scripts/backfill_memory_type.py",
    "scripts/backfill_spatial.py",
    "scripts/reprocess_affect_llm.py",
    "scripts/rebuild_graph_with_ner.py",
    # ── shell scripts with embedded heredocs ───────────────────────
    "scripts/doctor.sh",
    "upgrade.sh",
    "install.sh",
    "scripts/e2e_test.py",
    # ── cognition modules (biggest finding of the audit) ───────────
    # Every path here opens nima.db directly to read cache rows or
    # write intermediate results. Each needs open_nima_db so the
    # WAL + checkpoint-on-close + mmap-cleanup invariants hold for
    # the cognition hot path too. Highest-priority cleanup batch
    # for the Tier 1.5 follow-up PR.
    "nima_core/cognition/reranker.py",
    "nima_core/cognition/synthesis_memory.py",
    "nima_core/cognition/memory_kernel_extractor.py",
    "nima_core/cognition/rrf_retriever.py",
    "nima_core/cognition/boundary_detector.py",
    "nima_core/cognition/case_memory.py",
    "nima_core/cognition/profile_manager.py",
    "nima_core/cognition/keyword_retriever.py",
    "nima_core/cognition/precog_actions.py",
    # sqlean-based ops repair helpers — should also route through
    # open_nima_db for consistency with the rest of the repair ladder.
    "scripts/ops/_repair_row_copy.py",
    "scripts/ops/_repair_drop_peripheral.py",
    "scripts/ops/_repair_from_recover.py",
    # Migration script from legacy graph.sqlite to nima.db — should
    # route destination through open_nima_db once the migration is
    # running on hardened infrastructure.
    "scripts/migrate_to_unified_db.py",
    # Migration 007 merges memory_graph.db into nima.db; it necessarily
    # opens both databases before the unified conn wrapper is available.
    "nima_core/storage/migrations/007_merge_memory_graph.py",
    # ── standalone nima_core modules that write nima.db ───────────
    "nima_core/dream_db_sync.py",
    "nima_core/delta_scorer.py",
    "nima_core/lucid_moments.py",
    "nima_core/memory_pruner.py",
    # Connection pool — the spec calls this out for Tier 3 audit.
    "nima_core/connection_pool.py",
    # ── storage layer leftovers ────────────────────────────────────
    # hebbian_updater.py has one raw connect on a tmp_db init path
    # — should route through open_nima_db for the main DB cases.
    "nima_core/storage/hebbian_updater.py",
    # db_health.py has a BEGIN IMMEDIATE concurrent-writer probe
    # that uses stdlib sqlite3 on purpose; moving it to open_nima_db
    # needs care since the probe must NOT go through the checkpoint
    # wrapper. Keep pending until we design the surgery.
    "nima_core/storage/db_health.py",
}

# Test fixtures and benchmarks that open their own throwaway SQLite files.
# They're not production writers and don't corrupt nima.db on failure.
TEST_FIXTURES_ALLOWED: Set[str] = {
    "tests/test_cortical_filter_benchmark.py",
    "tests/test_somni_integration.py",
    "tests/test_somni_uncertainty.py",
    "tests/test_phase3_tool_calls.py",
    "tests/test_entity_rrf_signal.py",
    "tests/test_cortical_filter_validation.py",
    "tests/test_ner_validation.py",
    "tests/test_pr3_async_enrichment.py",
    "tests/test_hebbian_schema.py",
    "tests/test_darwinism_sqlite.py",
    "tests/federation/test_sync_daemon.py",
    "tests/federation/test_offline_degradation.py",
    "tests/federation/test_hub_endpoints.py",
    "tests/federation/test_resolver_cache.py",
    "tests/federation/test_narrative.py",
    "tests/storage/test_db_repair_script.py",
    "tests/storage/test_db_health_monitor.py",
    "tests/storage/test_db_health.py",
    "tests/storage/test_double_writer_detector.py",
    "tests/integration/test_corrupt_db_end_to_end.py",
    "tests/test_unified_db.py",
    "tests/mcp/test_dedup_end_to_end.py",
    "tests/mcp/test_namespace_bleed.py",
    "tests/test_entity_dedup_migration.py",
    "tests/test_migration_framework.py",
    "tests/test_incremental_graph_build.py",
    "tests/test_ner_integration.py",
    "tests/storage/test_hardened_open.py",  # this suite checks the helper
    "tests/storage/test_no_raw_sqlite_connect.py",  # mentions the pattern in strings
    "tests/storage/test_migration_007.py",  # uses throwaway SQLite files for migration testing
    "tests/test_writer_lock_universal.py",
    "tests/test_nima_db_migrations.py",
}

PATTERN = re.compile(r"\bsqlite3\.connect\s*\(")
SQLEAN_PATTERN = re.compile(r"\bsqlean\b\s*\.\s*connect\s*\(")


def _scan_python_files() -> list[tuple[str, int, str]]:
    """Return list of (relative_path, line_number, line_text) for every
    raw sqlite3.connect( outside the allowlist."""
    violations: list[tuple[str, int, str]] = []

    for path in REPO_ROOT.rglob("*.py"):
        rel = str(path.relative_to(REPO_ROOT))

        # Skip vendored / generated code
        if "__pycache__" in rel or rel.startswith(".venv"):
            continue

        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue

        if not PATTERN.search(text) and not SQLEAN_PATTERN.search(text):
            continue

        allowed = (
            rel in ALLOWED
            or rel in MIGRATION_PENDING
            or rel in TEST_FIXTURES_ALLOWED
            or rel in NON_NIMA_DB
        )
        if allowed:
            continue

        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.lstrip()
            # Skip comment lines and docstring-style references to the
            # pattern as an identifier (common in failure-mode docs).
            if stripped.startswith("#"):
                continue
            if PATTERN.search(line) or SQLEAN_PATTERN.search(line):
                violations.append((rel, lineno, line.strip()))

    return violations


def _scan_shell_files() -> list[tuple[str, int, str]]:
    """Scan .sh files for sqlite3.connect inside embedded Python heredocs.

    Only flags files NOT in the allowlist — scripts/doctor.sh is a
    known exception tracked in MIGRATION_PENDING.
    """
    violations: list[tuple[str, int, str]] = []
    for path in REPO_ROOT.rglob("*.sh"):
        rel = str(path.relative_to(REPO_ROOT))
        if rel in MIGRATION_PENDING:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if PATTERN.search(line):
                violations.append((rel, lineno, line.strip()))
    return violations


def test_no_raw_sqlite_connect_outside_storage_module() -> None:
    """Fails if a new raw sqlite3.connect appears outside the allowlist."""
    py_violations = _scan_python_files()
    sh_violations = _scan_shell_files()
    all_violations = py_violations + sh_violations

    if all_violations:
        lines = [
            "Raw sqlite3.connect( found outside the hardened entry point.",
            "Use `from nima_core.storage import open_nima_db` instead.",
            "If this is a legitimate exception, add the file path to",
            "tests/storage/test_no_raw_sqlite_connect.py::ALLOWED",
            "(or MIGRATION_PENDING if this is existing tech debt).",
            "",
            "Violations:",
        ]
        for rel, lineno, line in all_violations:
            lines.append(f"  {rel}:{lineno}: {line}")

        raise AssertionError("\n".join(lines))


def test_migration_pending_entries_still_exist() -> None:
    """Guard against stale MIGRATION_PENDING entries.

    If someone migrates a script and forgets to remove it from
    MIGRATION_PENDING, the allowlist silently covers a clean file.
    This test fails when an entry in MIGRATION_PENDING no longer
    actually contains a raw sqlite3.connect — forcing the cleanup.
    """
    stale: list[str] = []
    for rel in MIGRATION_PENDING:
        path = REPO_ROOT / rel
        if not path.exists():
            stale.append(f"{rel} (file missing — remove from list)")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if not PATTERN.search(text) and not SQLEAN_PATTERN.search(text):
            stale.append(f"{rel} (no raw sqlite3/sqlean.connect — remove from list)")

    assert not stale, (
        "MIGRATION_PENDING has stale entries:\n  "
        + "\n  ".join(stale)
    )
