#!/usr/bin/env python3
"""NER backfill with LLM extraction using MiniMax-M2.7.

Usage:
    PYTHONPATH=/path/to/nima-core python3 scripts/backfill_ner_llm.py [--db PATH] [--batch-size N]

Environment:
    NIMA_DB_PATH - path to the NIMA SQLite database (defaults to ~/.nima/memory/nima.db)
"""
import json
import logging
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

# Derive project root relative to this script so imports work in CI/containers
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nima_core.config import _load_nima_dotenv
from nima_core.llm_client import llm_complete

logger = logging.getLogger(__name__)
_ENTITY_COLS_CACHE: Dict[int, set] = {}
_ENTITY_COLTYPE_CACHE: Dict[int, Dict[str, str]] = {}


def _json_changed_fields(old_attrs, new_attrs):
    """SQLite trigger helper expected by current NIMA schema."""
    try:
        old = json.loads(old_attrs) if old_attrs else {}
        new = json.loads(new_attrs) if new_attrs else {}
    except (json.JSONDecodeError, TypeError):
        return "[]"
    if not isinstance(old, dict) or not isinstance(new, dict):
        return "[]"
    changed = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
    return json.dumps(changed)


def _connect_db(path: str) -> sqlite3.Connection:
    """Create SQLite connection with required custom functions registered."""
    conn = sqlite3.connect(path)
    conn.create_function("json_changed_fields", 2, _json_changed_fields)
    return conn


def _entity_columns(db: sqlite3.Connection) -> set:
    """Return cached set of columns in entities table for schema-flex writes."""
    key = id(db)
    if key in _ENTITY_COLS_CACHE:
        return _ENTITY_COLS_CACHE[key]
    cols = {
        row[1]
        for row in db.execute("PRAGMA table_info(entities)").fetchall()
        if len(row) > 1
    }
    _ENTITY_COLS_CACHE[key] = cols
    return cols


def _entity_col_types(db: sqlite3.Connection) -> Dict[str, str]:
    key = id(db)
    if key in _ENTITY_COLTYPE_CACHE:
        return _ENTITY_COLTYPE_CACHE[key]
    types = {
        row[1]: str(row[2] or "").upper()
        for row in db.execute("PRAGMA table_info(entities)").fetchall()
        if len(row) > 2
    }
    _ENTITY_COLTYPE_CACHE[key] = types
    return types

# CLI / env config
DEFAULT_DB = os.path.expanduser("~/.nima/memory/nima.db")
DB = os.environ.get("NIMA_DB_PATH", DEFAULT_DB)

# Skip words — hoisted out of the hot loop
SKIP_WORDS: set = frozenset({
    "The", "This", "That", "These", "There", "Their", "They",
    "What", "When", "Where", "How", "Why", "Which", "Some",
    "Just", "Not", "And", "For", "But", "You", "Your", "It",
    "Is", "In", "On", "At", "To", "Of", "Or", "As", "So",
    "Do", "Did", "We", "Our", "My", "Me", "He", "She",
    "His", "Her", "Him", "No", "Yes", "Also", "After", "Before",
    "Between", "Under", "Over", "Through", "With", "Without",
    "About", "Then", "Once", "Even", "Only", "More", "Most",
    "Much", "Very", "Now", "Here", "A", "An", "All", "Any",
    "Are", "Was", "Were", "Be", "Been", "Being", "Can", "Will",
    "I",
    # Common non-entity capitalized words / pronouns
    "Data", "File", "One", "Two", "New", "First", "Last",
    "Other", "Each", "Make", "Used", "Using", "Set", "See",
    "Get", "Run", "Call", "Need", "Want", "Work", "Back",
    "Time", "Day", "Way", "Things", "Good", "Best",
})


def upsert_entity(db: sqlite3.Connection, name: str, etype: str, method: str) -> int:
    """Get or create entity, bumping mention_count on existing rows."""
    name_lower = name.lower().strip()
    etype_upper = etype.upper().strip()
    cols = _entity_columns(db)
    col_types = _entity_col_types(db)

    row = db.execute(
        "SELECT id FROM entities WHERE name = ? COLLATE NOCASE AND type = ?",
        (name_lower, etype_upper),
    ).fetchone()
    if row:
        now_ms = int(time.time() * 1000)
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
        seen_is_int = "INT" in col_types.get("last_seen", "")
        seen_val = now_ms if seen_is_int else now_iso
        if "mention_count" in cols:
            if "updated_at" in cols:
                db.execute(
                    "UPDATE entities SET mention_count = mention_count + 1, last_seen = ?, updated_at = ? WHERE id = ?",
                    (seen_val, now_iso, row[0]),
                )
            else:
                db.execute(
                    "UPDATE entities SET mention_count = mention_count + 1, last_seen = ? WHERE id = ?",
                    (seen_val, row[0]),
                )
        else:
            db.execute(
                "UPDATE entities SET occurrence_count = occurrence_count + 1, last_seen = ? WHERE id = ?",
                (seen_val, row[0]),
            )
        return row[0]

    now_ms = int(time.time() * 1000)
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%S")
    # Support both migrated and canonical unified entities schemas.
    if {"created_at", "updated_at", "mention_count", "attributes_json", "extraction_method"}.issubset(cols):
        cur = db.execute(
            """INSERT INTO entities 
               (name, type, created_at, updated_at, mention_count, first_seen, last_seen, extraction_method,
                occurrence_count, attributes_json, attributes, workspace_path)
               VALUES (?, ?, ?, ?, 1, ?, ?, ?, 1, '{}', '', '')""",
            (name_lower, etype_upper, now_iso, now_iso, now_ms, now_ms, method),
        )
    else:
        cur = db.execute(
            """INSERT INTO entities
               (name, type, attributes, first_seen, last_seen, occurrence_count, workspace_path)
               VALUES (?, ?, '{}', ?, ?, 1, '')""",
            (name_lower, etype_upper, now_ms, now_ms),
        )
    return cur.lastrowid if cur.lastrowid else -1


def extract_patterns(text: str) -> List[Tuple[str, str, str]]:
    """Regex-only entity extraction — no LLM, no side effects."""
    entities: List[Tuple[str, str, str]] = []

    for e in set(re.findall(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", text)):
        entities.append((e, "EMAIL", "pattern"))
    for u in set(re.findall(r'https?://[^\s<>"\']+', text)):
        entities.append((u, "URL", "pattern"))
    for d in set(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text)):
        entities.append((d, "DATE", "pattern"))
    for ip in set(re.findall(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", text)):
        parts = ip.split(".")
        if all(0 <= int(p) <= 255 for p in parts if p.isdigit()):
            entities.append((ip, "IP_ADDRESS", "pattern"))

    # Proper nouns — capitalized words not at sentence start
    sentences = re.split(r"[.!?\n]", text)
    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        words = sent.split()
        for w in words:
            clean = re.sub(r"[^a-zA-Z]", "", w)
            if len(clean) >= 3 and clean[0].isupper() and clean[1:].islower():
                if clean not in SKIP_WORDS and (clean, "PERSON", "pattern") not in entities:
                    entities.append((clean, "PERSON", "pattern"))

    return entities


def extract_with_llm(text: str) -> List[Tuple[str, str, str]]:
    """LLM-assisted extraction — call sparingly."""
    result = llm_complete(
        f'Extract named entities as JSON only: {{"entities": [{{"name": "X", "type": "CONCEPT"}}]}}\n\n{text[:1200]}',
        max_tokens=300,
        timeout=20,
        system=(
            "Extract people, orgs, tools, concepts, events, products, places. "
            "Types: PERSON, ORGANIZATION, TOOL, CONCEPT, EVENT, PRODUCT, LOCATION, DATE, PROJECT. "
            "Return ONLY valid JSON with no markdown fences."
        ),
    )
    if not result:
        return []

    try:
        jm = re.search(r"\{.*\}", result, re.DOTALL)
        if not jm:
            return []
        parsed = json.loads(jm.group())
    except json.JSONDecodeError as exc:
        logger.warning("LLM returned invalid JSON: %s", exc)
        return []
    except (AttributeError, TypeError) as exc:
        logger.warning("Unexpected LLM response shape: %s", exc)
        return []

    entities: List[Tuple[str, str, str]] = []
    for ent in parsed.get("entities", []):
        if not isinstance(ent, dict):
            continue
        n = str(ent.get("name", "")).strip()
        t = str(ent.get("type", "CONCEPT")).strip()
        if n and len(n) > 1 and n.lower() not in {"the", "and", "for"}:
            entities.append((n, t, "llm"))

    return entities


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Backfill NER entities into the NIMA DB.")
    parser.add_argument("--db", default=DB, help="Path to NIMA SQLite database")
    parser.add_argument("--batch-size", type=int, default=200, help="Commit interval")
    args = parser.parse_args()

    db_path = os.path.expanduser(args.db)
    if not os.path.exists(db_path):
        print(f"❌ Database not found: {db_path}")
        sys.exit(1)

    db = _connect_db(db_path)
    db.execute("PRAGMA journal_mode=WAL")

    # Stable worklist
    missing = db.execute(
        """SELECT id, text FROM memory_nodes 
           WHERE id NOT IN (SELECT DISTINCT memory_id FROM memory_entities)
           AND text IS NOT NULL AND length(text) > 10
           ORDER BY id ASC"""
    ).fetchall()

    total = len(missing)
    print(f"Total missing NER: {total}")
    if total == 0:
        print("Nothing to do!")
        db.close()
        return

    start = time.time()
    link_count = 0
    llm_calls = 0
    llm_success = 0
    llm_errors = 0
    now_ms = int(time.time() * 1000)

    for idx, (mid, text) in enumerate(missing):
        text_str = str(text or "")[:2000]
        if len(text_str.strip()) < 15:
            continue

        entities_list: List[Tuple[str, str, str]] = extract_patterns(text_str)

        # LLM every 3rd one for richer extraction
        if idx % 3 == 0:
            try:
                llm_ents = extract_with_llm(text_str)
                llm_calls += 1
                if llm_ents:
                    llm_success += 1
                entities_list.extend(llm_ents)
            except Exception as exc:
                llm_errors += 1
                logger.error("LLM extraction failed for memory_id=%d: %s", mid, exc)

        # Deduplicate and store
        seen: set = set()
        for name, etype, method in entities_list:
            key = (name.lower(), etype.upper())
            if key in seen:
                continue
            seen.add(key)

            eid = upsert_entity(db, name, etype, method)
            before = db.total_changes
            db.execute(
                "INSERT OR IGNORE INTO memory_entities (memory_id, entity_id, role, enriched_at) VALUES (?, ?, ?, ?)",
                (mid, eid, etype.lower(), now_ms),
            )
            if db.total_changes > before:
                link_count += 1

        if idx % args.batch_size == 0 and idx > 0:
            db.commit()
            elapsed = time.time() - start
            rate = idx / elapsed if elapsed > 0 else 1
            print(
                f"  {idx}/{total} ({idx/total*100:.1f}%) "
                f"- {link_count} links - LLM: {llm_success}/{llm_calls} "
                f"(errors: {llm_errors}) "
                f"- ETA: {(total-idx)/rate:.0f}s"
            )

        time.sleep(0.25)  # ~4 req/s

    db.commit()
    final = db.execute("SELECT COUNT(DISTINCT memory_id) FROM memory_entities").fetchone()[0]
    ecount = db.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    elapsed = time.time() - start

    print(f"\n✅ Done in {elapsed:.0f}s")
    print(f"  Memories with entities: {final}")
    print(f"  Total entities: {ecount}")
    print(f"  Links created: {link_count}")
    print(f"  LLM: {llm_success}/{llm_calls} succeeded ({llm_errors} errors)")
    db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
