#!/usr/bin/env python3
"""
NIMA Core — Cortical Backfill CLI
===================================

Populate brain-spatial metadata (lobe, region, cortex) on all existing memories
in NIMA's unified database. This activates the **Thalamic Router** and enables
**Hippocampal Indexing** for +34% recall boost via cortical pre-filtering.

**Brain Terminology:**
- **Frontal Lobe** (lobe column) = project/person context (e.g., david, nima, nova-hive)
- **Temporal Lobe** (region column) = semantic topic (e.g., auth, deployment, testing)
- **Parietal Cortex** (cortex column) = memory type class (facts/events/discoveries/preferences/advice)
- **Thalamus** = routing system that decides cortical region per memory
- **Hippocampus** = spatial indexer mapping memories to brain regions

**Usage:**
    # Preview changes (dry-run)
    python -m nima_core.cli.backfill_cortical --dry-run

    # Execute backfill
    python -m nima_core.cli.backfill_cortical

    # Custom batch size
    python -m nima_core.cli.backfill_cortical --batch-size 500

    # Custom database path
    python -m nima_core.cli.backfill_cortical --db-path /path/to/nima.db
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..config import get_db_path
from ..storage.unified_db import get_unified_conn
from ..cognition.cortical_filter import _RELATIONSHIP_PATTERNS, CorticalFilterEngine

logger = logging.getLogger(__name__)


# ── Thalamic Router — Person/Project Detection (Frontal Lobe) ──────────────────

PERSON_NAMES = [
    "david",
    "nova",
    "korben",
    "lilu",
    "diva",
    "vito",
    "ruby",
    "melissa",
    "atlas",
    "knox",
    "pinky",
    "jac",
    "phil",
]

PROJECT_NAMES = [
    "nima",
    "nima-core",
    "nova-hive",
    "openclaw",
    "driftwood",
    "trading",
    "anythingllm",
    "lightrag",
    "sonarqube",
    "n8n",
    "doppler",
    "clerk",
    "mcp",
    "llm",
    "ollama",
    "github",
    "discord",
    "telegram",
    "codex",
    "acpx",
]

FRONTAL_LOBE_KEYWORDS = PERSON_NAMES + PROJECT_NAMES


# ── Thalamic Router — Topic Detection (Temporal Lobe) ──────────────────────────

TEMPORAL_LOBE_TOPICS = [
    "auth",
    "authentication",
    "deployment",
    "deploy",
    "docker",
    "testing",
    "test",
    "benchmark",
    "memory",
    "memory-system",
    "retrieval",
    "api",
    "database",
    "db",
    "security",
    "trading",
    "frontend",
    "backend",
    "devops",
    "ci",
    "cd",
    "pipeline",
    "vector",
    "embedding",
    "llm",
    "model",
    "skill",
    "coding",
    "research",
    "infra",
    "infrastructure",
    "config",
    "configuration",
    "ssh",
    "gateway",
    "bot",
    "agent",
    "subagent",
    "workflow",
    "automation",
    "cron",
    "backup",
    "migration",
    "refactor",
    "bug",
    "debug",
    "error",
    "crash",
    "startup",
    "shutdown",
    "networking",
    "ssh-tunnel",
    "tailnet",
    "tailscale",
    "websocket",
    "channel",
    "message",
    "notification",
    "healthcheck",
    "monitoring",
    "logging",
    "metrics",
    "performance",
    "optimization",
    "cache",
    "indexing",
    "graph",
    "knowledge",
    "context",
    "prompt",
    "prompting",
    "chain",
    "router",
    "orchestrator",
    "orchestration",
    "dispatch",
    "planning",
    "mission",
    "task",
    "delegation",
    "review",
    "pr",
    "pull-request",
    "merge",
    "branch",
    "commit",
]


# ── Hippocampal Indexer — Cortex Classification (Parietal Lobe) ────────────────

CORTEX_PATTERNS: Dict[str, list[str]] = {
    "hall_facts": [
        r"\bdecided\b",
        r"\bchose\b",
        r"\bconfigured\b",
        r"\bfact\b",
        r"\buses\b",
        r"\binstalled\b",
        r"\bset up\b",
        r"\bcreated\b",
        r"\badded\b",
        r"\bremoved\b",
        r"\brenamed\b",
    ],
    "hall_events": [
        r"\bdebug\b",
        r"\bsession\b",
        r"\bhappened\b",
        r"\bbug\b",
        r"\bcrash\b",
        r"\berror\b",
        r"\bfailed\b",
        r"\bfixed\b",
        r"\bresolved\b",
        r"\bdeployed\b",
        r"\bdeploy\b",
        r"\brestarted\b",
        r"\bstarted\b",
        r"\bstopped\b",
        r"\bupdated\b",
    ],
    "hall_discoveries": [
        r"\blearned\b",
        r"\bdiscovered\b",
        r"\binsight\b",
        r"\bpattern\b",
        r"\brealized\b",
        r"\bfigured out\b",
        r"\bunderstand\b",
        r"\bfound\b",
        r"\buncovered\b",
        r"\bidentified\b",
    ],
    "hall_preferences": [
        r"\bprefer\b",
        r"\blike\b",
        r"\bwant\b",
        r"\bhate\b",
        r"\bdislike\b",
        r"\bfavorite\b",
        r"\blove\b",
        r"\bannoying\b",
        r"\bfrustrating\b",
        r"\benjoy\b",
    ],
    "hall_advice": [
        r"\badvice\b",
        r"\brecommend\b",
        r"\bhow to\b",
        r"\bsuggest\b",
        r"\bbest practice\b",
        r"\bshould\b",
        r"\btip\b",
        r"\btips\b",
        r"\bnote to self\b",
        r"\bremember to\b",
    ],
}


# ── Data Structures ────────────────────────────────────────────────────────────

@dataclass
class CorticalAssignment:
    """Result of thalamic routing for a single memory."""

    memory_id: int
    text: str
    lobe: Optional[str] = None
    region: Optional[str] = None
    cortex: Optional[str] = None

    @property
    def is_fully_classified(self) -> bool:
        return all([self.lobe, self.region, self.cortex])

    @property
    def has_any_assignment(self) -> bool:
        return any([self.lobe, self.region, self.cortex])


@dataclass
class BackfillReport:
    """Summary report after backfill completes."""

    total_processed: int = 0
    lobe_assigned: int = 0
    region_assigned: int = 0
    cortex_assigned: int = 0
    fully_classified: int = 0  # All three fields (lobe, region, cortex) set
    partially_classified: int = 0  # 1-2 fields set, not all three
    unclassified: int = 0
    skipped_existing: int = 0

    def summarize(self) -> str:
        lines = [
            "",
            "=" * 60,
            "🧠 Cortical Backfill Report",
            "=" * 60,
            f"Total memories processed:  {self.total_processed}",
            f"  → Frontal Lobe assigned:  {self.lobe_assigned}",
            f"  → Temporal Lobe assigned: {self.region_assigned}",
            f"  → Parietal Cortex assigned:{' ' * 10}{self.cortex_assigned}",
            f"  → Fully classified (all 3 fields): {self.fully_classified}",
            f"  → Partially classified:    {self.partially_classified}",
            f"  → Remained unclassified:   {self.unclassified}",
            f"  → Skipped (existing data): {self.skipped_existing}",
            "=" * 60,
        ]

        return "\n".join(lines)


# ── Thalamic Router Implementation ─────────────────────────────────────────────

def _detect_frontal_lobe(text: str) -> Optional[str]:
    """
    Detect Frontal Lobe associations (person/project context).

    Searches memory text for known person names and project names.
    Returns the first match found, or None if no associations detected.

    Args:
        text: Memory text to analyze

    Returns:
        Detected lobe value (e.g., 'david', 'nima-core', 'nova-hive') or None
    """
    text_lower = text.lower()

    # Relationship question detection: route to speaker (user), not subject.
    # E.g., "Who is Melissa to you?" → user lobe, not melissa lobe.
    # This matches the CorticalFilterEngine behavior at runtime.
    for pattern in _RELATIONSHIP_PATTERNS:
        if pattern.search(text):
            return "user"

    # Check person names first (higher priority)
    for name in PERSON_NAMES:
        if re.search(rf"\b{name}\b", text_lower):
            return name

    # Check project names
    for project in PROJECT_NAMES:
        if re.search(rf"\b{re.escape(project)}\b", text_lower):
            return project

    return None


def _detect_temporal_lobe(text: str) -> Optional[str]:
    """
    Detect Temporal Lobe regions (semantic topic).

    Searches memory text for topic keywords and returns the most relevant topic.

    Args:
        text: Memory text to analyze

    Returns:
        Detected region value (e.g., 'auth', 'deployment', 'testing') or None
    """
    text_lower = text.lower()
    found_topics = []

    # Sort longest-first to avoid partial matches (e.g. agent vs subagent)
    for topic in sorted(TEMPORAL_LOBE_TOPICS, key=len, reverse=True):
        # Use word boundary matching for short topics, substring for compound
        if len(topic) <= 3:
            if re.search(rf"\b{re.escape(topic)}\b", text_lower):
                found_topics.append(topic)
        else:
            if topic.replace("-", " ") in text_lower or topic in text_lower:
                found_topics.append(topic)

    # Return first match (most specific topics are listed first)
    if found_topics:
        return found_topics[0]

    return None


def _classify_cortex(text: str) -> Optional[str]:
    """
    Classify Parietal Cortex type (memory classification).

    Uses keyword patterns to determine memory type:
    - hall_facts: Decisions, configurations, established facts
    - hall_events: Debug sessions, bugs, deployments, incidents
    - hall_discoveries: Learnings, insights, patterns
    - hall_preferences: Likes/dislikes, preferences
    - hall_advice: Recommendations, how-to guides

    Args:
        text: Memory text to analyze

    Returns:
        Cortex classification (e.g., 'hall_facts', 'hall_events') or None
    """
    text_lower = text.lower()

    for cortex_type, patterns in CORTEX_PATTERNS.items():
        for pattern in patterns:
            if re.search(pattern, text_lower):
                return cortex_type

    return None


def route_memory(text: str) -> CorticalAssignment:
    """
    Activate the Thalamic Router for a single memory.

    Uses the same CorticalFilterEngine as runtime routing to ensure
    consistent canonical outputs (person_David Dorta, hall_facts, etc.)
    rather than the raw-token outputs of the bespoke detectors.

    Args:
        text: Memory text to route

    Returns:
        CorticalAssignment with detected metadata
    """
    assignment = CorticalAssignment(memory_id=0, text=text)
    engine = CorticalFilterEngine()
    assignment.lobe = engine.detect_frontal_lobe(text)
    assignment.region = engine.detect_temporal_region(text)
    assignment.cortex = engine.detect_parietal_cortex(text)
    return assignment


# ── Hippocampal Indexing — Database Operations ─────────────────────────────────

def fetch_unclassified_memories(
    conn: Any,
    batch_size: int = 1000,
    last_seen_id: int = 0,
    target_column: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Query the Limbic Archive for memories missing cortical metadata.

    Retrieves memories where the target column (or all columns if None) is NULL/missing.
    Uses keyset pagination (WHERE id > last_seen_id) for stable pagination that
    doesn't skip rows after updates are committed.

    Args:
        conn: Database connection
        batch_size: Number of memories to fetch per batch
        last_seen_id: Last memory ID from previous batch (keyset pagination)
        target_column: Specific column to check (lobe/region/cortex), or None for all

    Returns:
        List of memory records with id, text, and existing cortical values
    """
    if target_column == "cortex":
        query = """
            SELECT id, text, lobe, region, cortex
            FROM memory_nodes
            WHERE id > ? AND (cortex IS NULL OR cortex = '')
            ORDER BY id ASC
            LIMIT ?
        """
        cursor = conn.execute(query, (last_seen_id, batch_size))
    elif target_column == "region":
        query = """
            SELECT id, text, lobe, region, cortex
            FROM memory_nodes
            WHERE id > ? AND (region IS NULL OR region = '')
            ORDER BY id ASC
            LIMIT ?
        """
        cursor = conn.execute(query, (last_seen_id, batch_size))
    elif target_column == "lobe":
        query = """
            SELECT id, text, lobe, region, cortex
            FROM memory_nodes
            WHERE id > ? AND (lobe IS NULL OR lobe = '')
            ORDER BY id ASC
            LIMIT ?
        """
        cursor = conn.execute(query, (last_seen_id, batch_size))
    else:
        # All three missing — use OR so partially classified memories are also picked up
        query = """
            SELECT id, text, lobe, region, cortex
            FROM memory_nodes
            WHERE id > ?
              AND (lobe IS NULL OR lobe = ''
                   OR region IS NULL OR region = ''
                   OR cortex IS NULL OR cortex = '')
            ORDER BY id ASC
            LIMIT ?
        """
        cursor = conn.execute(query, (last_seen_id, batch_size))

    rows = cursor.fetchall()

    return [
        {
            "id": row[0],
            "text": row[1],
            "existing_lobe": row[2],
            "existing_region": row[3],
            "existing_cortex": row[4],
        }
        for row in rows
    ]


def count_unclassified_memories(
    conn: Any, target_column: Optional[str] = None
) -> int:
    """
    Count total memories needing cortical backfill.

    Args:
        conn: Database connection
        target_column: Specific column to check (lobe/region/cortex), or None for all

    Returns:
        Number of unclassified memories
    """
    if target_column == "cortex":
        query = """
            SELECT COUNT(*)
            FROM memory_nodes
            WHERE cortex IS NULL OR cortex = ''
        """
    elif target_column == "region":
        query = """
            SELECT COUNT(*)
            FROM memory_nodes
            WHERE region IS NULL OR region = ''
        """
    elif target_column == "lobe":
        query = """
            SELECT COUNT(*)
            FROM memory_nodes
            WHERE lobe IS NULL OR lobe = ''
        """
    else:
        query = """
            SELECT COUNT(*)
            FROM memory_nodes
            WHERE (lobe IS NULL OR lobe = '')
              AND (region IS NULL OR region = '')
              AND (cortex IS NULL OR cortex = '')
        """

    cursor = conn.execute(query)
    return cursor.fetchone()[0]


def update_cortical_metadata(
    conn: Any,
    memory_id: int,
    lobe: Optional[str],
    region: Optional[str],
    cortex: Optional[str],
) -> None:
    """
    Engage Hippocampal Indexing — write cortical metadata to database.

    Updates a single memory with detected brain-spatial metadata.
    Only writes non-None values to avoid overwriting existing data.

    Args:
        conn: Database connection
        memory_id: Memory ID to update
        lobe: Frontal Lobe assignment (person/project)
        region: Temporal Lobe assignment (topic)
        cortex: Parietal Cortex assignment (memory type)
    """
    # Build dynamic UPDATE to only set non-None fields
    updates = []
    params = []

    if lobe is not None:
        updates.append("lobe = ?")
        params.append(lobe)
    if region is not None:
        updates.append("region = ?")
        params.append(region)
    if cortex is not None:
        updates.append("cortex = ?")
        params.append(cortex)

    if not updates:
        return

    # Column names in updates are hardcoded above — safe from injection
    query = "UPDATE memory_nodes SET " + ", ".join(updates) + " WHERE id = ?"
    params.append(memory_id)
    conn.execute(query, params)


def backfill_cortical_metadata(
    db_path: Optional[str] = None,
    batch_size: int = 1000,
    dry_run: bool = False,
    target_column: Optional[str] = None,
) -> BackfillReport:
    """
    Run the full cortical backfill pipeline.

    1. Queries Limbic Archive for unclassified memories
    2. Activates Thalamic Router on each memory
    3. Engages Hippocampal Indexing to write assignments
    4. Processes in batches with transaction safety
    5. Respects existing data — only fills NULL/missing columns

    Args:
        db_path: Optional database path override
        batch_size: Number of memories per batch
        dry_run: If True, preview changes without writing
        target_column: Specific column to backfill (lobe/region/cortex), or None for all missing

    Returns:
        BackfillReport with processing statistics
    """
    db = db_path or str(get_db_path())
    report = BackfillReport()

    print(f"🧠 Connecting to Limbic Archive: {db}")
    conn = get_unified_conn(db)

    total_pending = count_unclassified_memories(conn, target_column)
    print(f"📊 Found {total_pending} memories needing cortical metadata")
    if target_column:
        print(f"   Targeting only: {target_column} column")
    print()

    if total_pending == 0:
        print("✅ All targeted memories already have cortical metadata. Nothing to do.")
        conn.close()
        return report

    if dry_run:
        print("🔍 DRY-RUN MODE — no changes will be written\n")

    last_seen_id = 0
    processed_in_batch = 0

    try:
        while True:
            memories = fetch_unclassified_memories(conn, batch_size, last_seen_id, target_column)

            if not memories:
                break

            # Begin transaction for this batch
            if not dry_run:
                conn.execute("BEGIN TRANSACTION")

            for mem in memories:
                memory_id = mem["id"]
                text = mem["text"] or ""

                # Activate Thalamic Router
                assignment = route_memory(text)
                assignment.memory_id = memory_id

                report.total_processed += 1

                # Determine what to actually write (respect existing data)
                write_lobe = assignment.lobe if not mem["existing_lobe"] else None
                write_region = assignment.region if not mem["existing_region"] else None
                write_cortex = assignment.cortex if not mem["existing_cortex"] else None

                if write_lobe:
                    report.lobe_assigned += 1
                if write_region:
                    report.region_assigned += 1
                if write_cortex:
                    report.cortex_assigned += 1
                # Track fully classified: all three fields assigned in this run
                newly_lobe = write_lobe if assignment.lobe else None
                newly_region = write_region if assignment.region else None
                newly_cortex = write_cortex if assignment.cortex else None
                # Count as fully classified if this is the run that filled ALL three
                # (i.e., all three were filled from empty, and the previous run
                # had at least one still missing)
                if newly_lobe and newly_region and newly_cortex:
                    report.fully_classified += 1
                if not (write_lobe or write_region or write_cortex):
                    report.unclassified += 1
                # Partially classified: at least one field was filled but not all three
                if (write_lobe or write_region or write_cortex) and not (newly_lobe and newly_region and newly_cortex):
                    report.partially_classified += 1

                # Engage Hippocampal Indexing (write to DB)
                if not dry_run and (write_lobe or write_region or write_cortex):
                    update_cortical_metadata(
                        conn,
                        memory_id=memory_id,
                        lobe=write_lobe,
                        region=write_region,
                        cortex=write_cortex,
                    )

                # Progress logging
                processed_in_batch += 1
                if processed_in_batch % 100 == 0:
                    print(
                        f"  Processed {report.total_processed}/{total_pending} "
                        f"(F:{report.lobe_assigned} R:{report.region_assigned} "
                        f"C:{report.cortex_assigned})"
                    )

            # Commit transaction for this batch
            if not dry_run:
                conn.execute("COMMIT")

            # Keyset pagination: advance last_seen_id to the last processed memory
            # so the next batch picks up after where we just finished.
            last_seen_id = memories[-1]["id"]
            processed_in_batch = 0

    except Exception as e:
        if not dry_run:
            conn.execute("ROLLBACK")
        print(f"\n❌ Error during backfill: {e}", file=sys.stderr)
        raise
    finally:
        conn.close()

    return report


# ── CLI Entry Point ─────────────────────────────────────────────────────────────

def main() -> int:
    """CLI entry point for cortical backfill."""
    parser = argparse.ArgumentParser(
        description="Backfill brain-spatial metadata (lobe/region/cortex) on NIMA memories",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Preview changes without writing
  python -m nima_core.cli.backfill_cortical --dry-run

  # Execute backfill with default batch size (1000)
  python -m nima_core.cli.backfill_cortical

  # Custom batch size for memory-constrained systems
  python -m nima_core.cli.backfill_cortical --batch-size 500

  # Custom database path
  python -m nima_core.cli.backfill_cortical --db-path /path/to/nima.db
        """,
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without writing to database",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=1000,
        help="Number of memories to process per batch (default: 1000)",
    )
    parser.add_argument(
        "--db-path",
        help="Override database path",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose logging",
    )
    parser.add_argument(
        "--target",
        choices=["lobe", "region", "cortex"],
        help="Target specific column (default: all missing columns)",
    )

    args = parser.parse_args()

    # Configure logging
    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    print("=" * 60)
    print("🧠 NIMA Cortical Backfill — Thalamic Router Activation")
    print("=" * 60)
    print(f"Database:   {args.db_path or get_db_path()}")
    print(f"Batch size: {args.batch_size}")
    print(f"Target:     {args.target or 'all missing columns'}")
    print(f"Dry run:    {'YES' if args.dry_run else 'NO'}")
    print(f"Started:    {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    try:
        report = backfill_cortical_metadata(
            db_path=args.db_path,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
            target_column=args.target,
        )

        print(report.summarize())
        print(f"Completed:  {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")

        return 0

    except Exception as e:
        print(f"\n❌ Backfill failed: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
