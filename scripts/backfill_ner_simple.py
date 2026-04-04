#!/usr/bin/env python3
"""
NIMA NER Backfill Script (Simple Pattern-Based)
==================================================
Extracts simple named entities from memory_nodes using regex patterns
and populates the unified MemoryGraph database.

This is a lightweight alternative when LLM extraction is unavailable.

Usage:
    python3 scripts/backfill_ner_simple.py [--db PATH] [--batch-size N] [--dry-run]

Options:
    --db PATH         Path to unified SQLite DB (default: ~/.nima/memory/nima.db)
    --batch-size N    Nodes per batch (default: 64)
    --dry-run         Show counts without modifying the DB
"""

from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

_SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_SCRIPTS_DIR, ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

DEFAULT_DB = os.path.expanduser("~/.nima/memory/nima.db")

CONFIDENCE_BY_TYPE = {
    "EMAIL": 0.95,
    "URL": 0.95,
    "DATE": 0.85,
    "FILE": 0.7,
    "TOOL": 0.7,
    "CONSTANT": 0.7,
    "CODE_FUNCTION": 0.7,
    "DATABASE_TABLE": 0.75,
}


class SimpleEntityExtractor:
    """Pattern-based entity extractor."""

    # Regex patterns for common entity types
    PATTERNS = {
        # Email
        "EMAIL": r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b",
        # URLs
        "URL": r"https?://[^\s]+",
        # Dates (ISO format YYYY-MM-DD)
        "DATE": r"\b\d{4}-\d{2}-\d{2}\b",
        # File paths - capture just the filename
        "FILE": r"/([^\s\"\'`/]+)\.(py|json|sh|yaml|txt|md)",
        # Commands/Tools (word followed by flags)
        "TOOL": r"\b(python|npm|git|docker|curl|grep|sed|awk|bash)\b",
        # Programming concepts (all-caps variables, CamelCase classes)
        "CONSTANT": r"\b[A-Z_][A-Z0-9_]{2,}\b",
    }

    def __init__(self):
        self.ENTITY_EXTRACTORS: Dict[str, Callable[[str], List[str]]] = {}
        self._setup_code_function_extractor()
        self._setup_database_table_extractor()

    def _setup_code_function_extractor(self):
        # Patterns support unicode letters for international function names
        _CODE_FUNCTION_PATTERNS = [
            # Python: def, class, async
            r"(?:^|\n)\s*(?:async\s+)?def\s+([a-zA-Z_\u00C0-\u024F][a-zA-Z0-9_\u00C0-\u024F]*)\s*\(",
            r"(?:^|\n)\s*class\s+([A-Z][a-zA-Z0-9_\u00C0-\u024F]*)",
            # Python: lambdas and variable assignments
            r"(?:^|\n)\s*([a-zA-Z_\u00C0-\u024F][a-zA-Z0-9_\u00C0-\u024F]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)\s*=>|lambda\s+)",
            r"(?:^|\n)\s*@([a-zA-Z_][a-zA-Z0-9_]*)",
            # JavaScript/TypeScript: function declarations
            r"(?:^|\n)\s*(?:export\s+)?(?:async\s+)?function\s+([a-zA-Z_$][a-zA-Z0-9_$]*)\s*\(",
            # JavaScript/TypeScript: arrow functions, const/let/var
            r"(?:^|\n)\s*(?:export\s+)?(?:const|let|var)\s+([a-zA-Z_$][a-zA-Z0-9_$]*)\s*=\s*(?:async\s+)?\([^)]*\)\s*[=:]",
            r"(?:^|\n)\s*(?:export\s+)?(?:const|let|var)\s+([a-zA-Z_$][a-zA-Z0-9_$]*)\s*:\s*(?:[a-zA-Z_$][a-zA-Z0-9_$]*)\s*=",
            # JavaScript/TypeScript: class declarations
            r"(?:^|\n)\s*(?:export\s+)?class\s+([A-Z][a-zA-Z0-9_]*)",
            # JavaScript: array methods with arrow functions
            r"(?:^|\n)\s*(?:export\s+)?(?:async\s+)?\[[^\]]*\]\s*\.map\s*\(\s*(?:async\s+)?(?:(?:const|let|var)\s+)?([a-zA-Z_$][a-zA-Z0-9_$]*)\s*=>",
            # Java: method declarations
            r"(?:^|\n)\s*(?:public|private|protected|static|final)?\s*(?:(?:final|volatile|synchronized)\s+)?(?:<[^>]+>\s*)?(?:[a-zA-Z_][a-zA-Z0-9_<>, ]*?)\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\([^)]{0,100}\)",
            # Go/Rust: def/fn patterns
            r"(?:^|\n)\s*(?:def|fn|func)\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(",
            # Python: self.method patterns
            r"(?:^|\n)\s*def\s+(?:self\.)?([a-zA-Z_][a-zA-Z0-9_!?]*)",
            # Generic def without parens
            r"(?:^|\n)\s*def\s+([a-zA-Z_][a-zA-Z0-9_!?]*)\s*(?:\(|;|\n)",
            # Go: func with receiver
            r"(?:^|\n)\s*func\s+(?:(?:\([^)]+\)\s*))?([A-Z][a-zA-Z0-9_]*)",
            # Rust: pub fn
            r"(?:^|\n)\s*(?:pub\s+)?(?:async\s+)?fn\s+([a-zA-Z_][a-zA-Z0-9_]*)",
            # Rust: impl blocks
            r"(?:^|\n)\s*impl\s+(?:[a-zA-Z_<>, ]+\s+for\s+)?([A-Z][a-zA-Z0-9_]*)",
            # PHP/JS: function keyword
            r"(?:^|\n)\s*(?:public|private|protected|static)?\s*function\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*\(",
        ]

        _SKIP_WORDS = {
            "if",
            "else",
            "elif",
            "for",
            "while",
            "try",
            "catch",
            "return",
            "class",
            "def",
            "function",
            "import",
            "from",
            "export",
            "const",
            "let",
            "var",
            "public",
            "private",
            "protected",
            "static",
            "final",
            "async",
            "await",
            "new",
            "this",
            "self",
        }

        def extract_code_functions(text: str) -> List[str]:
            functions = []
            seen = set()
            for pattern in _CODE_FUNCTION_PATTERNS:
                try:
                    matches = re.finditer(pattern, text, re.MULTILINE | re.IGNORECASE)
                    for match in matches:
                        func_name = (
                            match.group(1).strip()
                            if match.lastindex
                            else match.group(0).strip()
                        )
                        if (
                            len(func_name) >= 2
                            and func_name not in seen
                            and not func_name.isupper()
                            and func_name.lower() not in _SKIP_WORDS
                        ):
                            functions.append(func_name)
                            seen.add(func_name)
                except re.error:
                    continue
            return list(set(functions))[:20]

        self.ENTITY_EXTRACTORS["CODE_FUNCTION"] = extract_code_functions

    def _setup_database_table_extractor(self):
        _DATABASE_TABLE_PATTERNS = [
            # SQLAlchemy: __tablename__ = 'users'
            r"__tablename__\s*=\s*['\"]([a-zA-Z_][a-zA-Z0-9_]*)['\"]",
            # SQL: CREATE TABLE
            r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"']?([a-zA-Z_][a-zA-Z0-9_]*)",
            # SQL: FROM with optional schema prefix (public.users) - start of line
            r"(?:^|\n)\s*FROM\s+(?:[a-zA-Z_][a-zA-Z0-9_]*\.)?([a-zA-Z_][a-zA-Z0-9_]*)",
            # SQL: FROM anywhere (for SQL in template literals/strings)
            r"FROM\s+(?:[a-zA-Z_][a-zA-Z0-9_]*\.)?([a-zA-Z_][a-zA-Z0-9_]*)",
            # SQL: JOIN patterns
            r"(?:LEFT|RIGHT|INNER|OUTER|CROSS)?\s*JOIN\s+[`\"']?([a-zA-Z_][a-zA-Z0-9_]*)",
            # SQL: INSERT/UPDATE/DELETE
            r"(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM)\s+[`\"']?([a-zA-Z_][a-zA-Z0-9_]*)",
            # SQL: DROP/TRUNCATE
            r"(?:DROP\s+TABLE|TRUNCATE)\s+(?:IF\s+EXISTS\s+)?[`\"']?([a-zA-Z_][a-zA-Z0-9_]*)",
            # JavaScript: db.table('name')
            r"db\.table\(['\"]([a-zA-Z_][a-zA-Z0-9_]*)['\"]",
            # Java/JPA: @Table(name = "users")
            r"@Table\s*\(\s*name\s*=\s*['\"]([a-zA-Z_][a-zA-Z0-9_]*)['\"]",
            # SQLAlchemy: Table('users', ...)
            r"Table\s*\(\s*['\"]([a-zA-Z_][a-zA-Z0-9_]*)['\"]",
            # Django ORM: User.objects.filter
            r"([A-Z][a-zA-Z0-9_]+)\.objects\.(?:filter|all|get|create|get_or_create)",
            # Django/Python ORM: class User(Model)
            r"(?:^|\n)\s*class\s+([A-Z][a-zA-Z0-9_]*)\s*\([^)]*(?:Model|Table|Base|Entity)[^)]*\)",
            # Quoted table names with backticks or double quotes
            r"FROM\s+`([a-zA-Z_][a-zA-Z0-9_]*)`",
            r"FROM\s+\"([a-zA-Z_][a-zA-Z0-9_]*)\"",
            # INTO with quoted names
            r"INTO\s+`([a-zA-Z_][a-zA-Z0-9_]*)`",
            r"INTO\s+\"([a-zA-Z_][a-zA-Z0-9_]*)\"",
        ]

        _SCHEMAS_TO_SKIP = {
            "public",
            "private",
            "admin",
            "schema",
            "information_schema",
            "pg_catalog",
            "mysql",
            "sys",
            "dbo",
        }
        # SQL keywords - but note that Django ORM class names like "Order" ARE valid table names
        _SQL_KEYWORDS = {
            "select",
            "from",
            "where",
            "join",
            "left",
            "right",
            "inner",
            "outer",
            "cross",
            "insert",
            "update",
            "delete",
            "create",
            "drop",
            "table",
            "index",
            "view",
            "trigger",
            "procedure",
            "function",
            "database",
            "if",
            "not",
            "exists",
            "primary",
            "key",
            "foreign",
            "references",
            "on",
            "as",
            "alias",
            "group",
            "by",
            "having",
            "limit",
            "offset",
            "union",
            "all",
            "distinct",
            "and",
            "or",
            "null",
            "default",
            "values",
            "set",
            "alter",
            "add",
            "column",
            "constraint",
            "unique",
            "check",
            "like",
            "in",
            "between",
            "is",
            "desc",
            "asc",
        }
        _SQL_KEYWORDS = {
            "select",
            "from",
            "where",
            "join",
            "left",
            "right",
            "inner",
            "outer",
            "cross",
            "insert",
            "update",
            "delete",
            "create",
            "drop",
            "table",
            "index",
            "view",
            "trigger",
            "procedure",
            "function",
            "database",
            "if",
            "not",
            "exists",
            "primary",
            "key",
            "foreign",
            "references",
            "on",
            "as",
            "alias",
            "order",
            "group",
            "by",
            "having",
            "limit",
            "offset",
            "union",
            "all",
            "distinct",
            "and",
            "or",
            "null",
            "default",
            "values",
            "set",
            "alter",
            "add",
            "column",
            "constraint",
            "unique",
            "check",
            "like",
            "in",
            "between",
            "is",
            "desc",
            "asc",
            "active",
            "status",
            "theme",
            "key",
        }
        _SQL_KEYWORDS = {
            "select",
            "from",
            "where",
            "join",
            "left",
            "right",
            "inner",
            "outer",
            "cross",
            "insert",
            "update",
            "delete",
            "create",
            "drop",
            "table",
            "index",
            "view",
            "trigger",
            "procedure",
            "function",
            "database",
            "if",
            "not",
            "exists",
            "primary",
            "key",
            "foreign",
            "references",
            "on",
            "as",
            "alias",
            "order",
            "group",
            "by",
            "having",
            "limit",
            "offset",
            "union",
            "all",
            "distinct",
            "and",
            "or",
            "not",
            "null",
            "default",
            "values",
            "set",
            "alter",
            "add",
            "column",
            "constraint",
            "unique",
            "check",
            "like",
            "in",
            "between",
            "is",
            "desc",
            "asc",
        }

        def extract_database_tables(text: str) -> List[str]:
            tables = []
            seen = set()
            for pattern in _DATABASE_TABLE_PATTERNS:
                try:
                    matches = re.finditer(pattern, text, re.MULTILINE | re.IGNORECASE)
                    for match in matches:
                        table_name = None
                        for i in range(
                            1, match.lastindex + 1 if match.lastindex else 1
                        ):
                            candidate = match.group(i)
                            if candidate and candidate.strip():
                                table_name = candidate.strip()
                                break
                        if not table_name:
                            continue
                        if (
                            len(table_name) >= 2
                            and table_name.lower() not in _SQL_KEYWORDS
                            and table_name.lower() not in _SCHEMAS_TO_SKIP
                            and table_name not in seen
                            and (
                                not table_name.isupper() or table_name.lower() == "sql"
                            )
                        ):
                            tables.append(table_name)
                            seen.add(table_name)
                except re.error:
                    continue
            return list(set(tables))[:15]

        self.ENTITY_EXTRACTORS["DATABASE_TABLE"] = extract_database_tables

    def extract(self, text: str) -> Dict[str, List[str]]:
        """Extract entities from text using patterns."""
        entities = {}
        found = set()

        for entity_type, pattern in self.PATTERNS.items():
            # Use case-insensitive for most patterns, but NOT for CONSTANT
            flags = re.IGNORECASE if entity_type != "CONSTANT" else 0
            matches = re.finditer(pattern, text, flags)
            entity_list = []
            for match in matches:
                entity_name = match.group(0).strip()
                if len(entity_name) > 2 and entity_name not in found:
                    entity_list.append(entity_name)
                    found.add(entity_name)

            if entity_list:
                entities[entity_type] = list(set(entity_list))[:10]

        for entity_type, extractor in self.ENTITY_EXTRACTORS.items():
            try:
                extracted = extractor(text)
                if extracted:
                    entities[entity_type] = list(set(extracted))[:20]
                    found.update(extracted)
            except Exception:
                continue

        return entities


def get_unenriched_nodes(
    conn: sqlite3.Connection,
    limit: int = 100,
    offset: int = 0,
) -> List[Tuple[int, str, int]]:
    """Fetch memory nodes that haven't been enriched yet."""
    rows = conn.execute(
        """
        SELECT mn.id, mn.text, mn.timestamp
        FROM memory_nodes mn
        WHERE mn.id NOT IN (
            SELECT DISTINCT me.memory_id FROM memory_entities me
        )
        AND mn.text IS NOT NULL
        AND mn.text != ''
        AND length(mn.text) > 10
        ORDER BY mn.timestamp DESC
        LIMIT ? OFFSET ?
        """,
        (limit, offset),
    ).fetchall()
    return rows


def extract_entity_id(
    conn: sqlite3.Connection,
    name: str,
    entity_type: str,
    extraction_method: str = "pattern_extraction",
    confidence: Optional[float] = None,
) -> int:
    """Get or create an entity, returning its ID."""
    name_lower = name.lower().strip()
    row = conn.execute(
        "SELECT id FROM entities WHERE name = ? AND type = ?",
        (name_lower, entity_type),
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE entities SET mention_count = mention_count + 1, last_seen = ?, confidence = COALESCE(?, confidence) WHERE id = ?",
            (datetime.now().isoformat(), confidence, row[0]),
        )
        return row[0]

    now = datetime.now().isoformat()
    cur = conn.execute(
        """INSERT INTO entities (name, type, mention_count, first_seen, last_seen, extraction_method, confidence)
           VALUES (?, ?, 1, ?, ?, ?, ?)""",
        (
            name_lower,
            entity_type,
            now,
            now,
            extraction_method,
            confidence if confidence is not None else 1.0,
        ),
    )
    lid = cur.lastrowid
    return int(lid) if lid is not None else -1


def store_entities(
    conn: sqlite3.Connection,
    memory_id: int,
    entities_dict: Dict[str, List[str]],
) -> int:
    """Store extracted entities to unified MemoryGraph DB."""
    stored = 0
    now = datetime.now().isoformat()

    for entity_type, names in entities_dict.items():
        confidence = CONFIDENCE_BY_TYPE.get(entity_type, 0.7)
        for name in names:
            try:
                entity_id = extract_entity_id(
                    conn, name, entity_type, "pattern_extraction", confidence
                )

                conn.execute(
                    """INSERT OR IGNORE INTO memory_entities 
                       (memory_id, entity_id, role, enriched_at)
                       VALUES (?, ?, ?, ?)""",
                    (memory_id, entity_id, entity_type.lower(), now),
                )

                stored += 1
            except sqlite3.IntegrityError:
                pass

    return stored


def backfill(
    db_path: str,
    batch_size: int = 64,
    dry_run: bool = False,
) -> int:
    """
    Extract entities from all memory nodes using patterns.

    Returns:
        Number of nodes processed.
    """
    if not os.path.exists(db_path):
        print(f"❌ Database not found: {db_path}", file=sys.stderr)
        return 0

    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row

    # Count unenriched
    total_unenriched = conn.execute(
        """
        SELECT COUNT(*) FROM memory_nodes mn
        WHERE mn.id NOT IN (SELECT DISTINCT me.memory_id FROM memory_entities me)
        AND length(COALESCE(mn.text, '')) > 10
        """
    ).fetchone()[0]

    print(f"📊 Database: {db_path}")
    print(f"📈 Unenriched nodes: {total_unenriched}")

    if dry_run:
        conn.close()
        print(f"🏃 Dry run: would process {total_unenriched} nodes")
        return total_unenriched

    extractor = SimpleEntityExtractor()
    processed = 0
    batch_num = 0
    start_time = time.time()

    while processed < total_unenriched:
        batch = get_unenriched_nodes(conn, limit=batch_size, offset=processed)
        if not batch:
            break

        batch_num += 1
        print(f"\n📦 Batch {batch_num}: Processing {len(batch)} nodes...")

        entities_total = 0

        for node_id, text, timestamp in batch:
            try:
                # Extract entities
                entities_dict = extractor.extract(text)

                # Store
                ents = store_entities(conn, node_id, entities_dict)
                entities_total += ents

            except Exception as e:
                print(f"  ❌ Node {node_id}: {e}")

        conn.commit()
        processed += len(batch)

        elapsed = time.time() - start_time
        rate = processed / elapsed if elapsed > 0 else 0
        remaining = (total_unenriched - processed) / rate if rate > 0 else 0

        pct = 100 * processed // max(1, total_unenriched)
        print(f"   ✅ Stored: {entities_total} entities")
        print(
            f"   Progress: {processed}/{total_unenriched} ({pct}%) | ETA: {remaining:.0f}s"
        )

    # Final stats
    final_entities = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    final_mem_entities = conn.execute(
        "SELECT COUNT(*) FROM memory_entities"
    ).fetchone()[0]
    final_entity_versions = conn.execute(
        "SELECT COUNT(*) FROM entity_versions"
    ).fetchone()[0]

    conn.close()

    elapsed = time.time() - start_time
    print(f"\n{'=' * 60}")
    print("✅ Entity Extraction Complete")
    print(f"   Nodes processed: {processed}/{total_unenriched}")
    print(f"   Entities created: {final_entities}")
    print(f"   Memory-Entity links: {final_mem_entities}")
    print(f"   Entity versions: {final_entity_versions}")
    print(f"   Elapsed time: {elapsed:.1f}s ({elapsed / max(1, processed):.2f}s/node)")
    print(f"{'=' * 60}")

    return processed


def main() -> int:
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Backfill NER extraction for NIMA memory nodes (simple pattern-based)"
    )
    parser.add_argument(
        "--db",
        type=str,
        help="Path to SQLite database (default: ~/.nima/memory/graph.sqlite)",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=64,
        help="Nodes per batch (default: 64)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be done without modifying the DB",
    )

    args = parser.parse_args()

    try:
        db_path = args.db or DEFAULT_DB
        processed = backfill(
            db_path=db_path,
            batch_size=args.batch_size,
            dry_run=args.dry_run,
        )
        return 0 if processed >= 0 else 1
    except Exception as e:
        print(f"❌ Error: {e}", file=sys.stderr)
        import traceback

        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
