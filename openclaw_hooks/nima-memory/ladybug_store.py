#!/usr/bin/env python3
"""
LadybugDB storage for NIMA Memory.
Called from index.js via execFileSync.

Author: NIMA Core Team
Date: 2026-02-15
"""
import sys
import json
import os
import time

# Add venv path for real_ladybug
VENV_PATHS = [
    os.path.expanduser("~/.openclaw/workspace/.venv/lib/python3.11/site-packages"),
    os.path.expanduser("~/.openclaw/workspace/.venv/lib/python3.13/site-packages"),
    os.path.expanduser("~/.openclaw/workspace/.venv/lib/python3.14/site-packages"),
]
for vp in VENV_PATHS:
    if os.path.exists(vp):
        sys.path.insert(0, vp)
        break

try:
    import real_ladybug as lb
    LADYBUG_AVAILABLE = True
except ImportError:
    LADYBUG_AVAILABLE = False

LADYBUG_DB = os.path.expanduser("~/.nima/memory/ladybug.lbug")
MAX_TEXT_LENGTH = 2000
MAX_SUMMARY_LENGTH = 500


def get_next_id(conn) -> int:
    """Get next available node ID."""
    result = conn.execute("MATCH (n:MemoryNode) RETURN max(n.id) as max_id")
    for row in result:
        max_id = row[0]
        return (max_id or 0) + 1
    return 1


def truncate(text: str, max_len: int) -> str:
    """Truncate text to max length."""
    if not text:
        return ""
    return text[:max_len] if len(text) <= max_len else text[:max_len-3] + "..."


def store_memory(data_file: str) -> bool:
    """
    Store memory turn to LadybugDB.
    
    AUDIT FIX 2026-02-16: Added proper transaction rollback (Issue #2)
    
    Args:
        data_file: Path to JSON file with memory data
        
    Returns:
        True if stored successfully
        
    Raises:
        Exception: On failure (error is also printed to stderr)
    """
    if not LADYBUG_AVAILABLE:
        print("error:real_ladybug not installed", file=sys.stderr)
        return False
    
    if not os.path.exists(LADYBUG_DB):
        print(f"error:database not found at {LADYBUG_DB}", file=sys.stderr)
        return False
    
    # AUDIT FIX: Parse JSON with explicit error handling
    try:
        with open(data_file, 'r') as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        print(f"error:invalid JSON in data file: {e}", file=sys.stderr)
        return False
    except FileNotFoundError:
        print(f"error:data file not found: {data_file}", file=sys.stderr)
        return False
    
    db = lb.Database(LADYBUG_DB)
    conn = lb.Connection(db)
    
    # Track created nodes for potential cleanup
    created_nodes = []
    
    try:
        # Load vector extension if available
        try:
            conn.execute("LOAD VECTOR")
        except:
            pass
        
        # Get next IDs
        base_id = get_next_id(conn)
        input_id = base_id
        contemplation_id = base_id + 1
        output_id = base_id + 2
        
        timestamp = data.get("timestamp", int(time.time() * 1000))
        turn_id = data.get("turn_id", f"turn_{timestamp}")
        affect_json = data.get("affect_json", "{}")
        session_key = data.get("session_key", "")
        conversation_id = data.get("conversation_id", "")
        fe_score = data.get("fe_score", 0.5)
        
        # AUDIT FIX: Track all operations for potential rollback
        # Note: LadybugDB doesn't have native transactions, so we track for cleanup
        
        # Insert input node
        conn.execute("""
            CREATE (n:MemoryNode {
                id: $id,
                timestamp: $timestamp,
                layer: 'input',
                text: $text,
                summary: $summary,
                who: $who,
                affect_json: $affect_json,
                session_key: $session_key,
                conversation_id: $conversation_id,
                turn_id: $turn_id,
                fe_score: $fe_score
            })
        """, {
            "id": input_id,
            "timestamp": timestamp,
            "text": truncate(data["input"]["text"], MAX_TEXT_LENGTH),
            "summary": truncate(data["input"]["summary"], MAX_SUMMARY_LENGTH),
            "who": data["input"].get("who", "unknown"),
            "affect_json": affect_json,
            "session_key": session_key,
            "conversation_id": conversation_id,
            "turn_id": turn_id,
            "fe_score": fe_score
        })
        created_nodes.append(input_id)
        
        # Insert contemplation node
        conn.execute("""
            CREATE (n:MemoryNode {
                id: $id,
                timestamp: $timestamp,
                layer: 'contemplation',
                text: $text,
                summary: $summary,
                who: 'self',
                affect_json: $affect_json,
                session_key: $session_key,
                conversation_id: $conversation_id,
                turn_id: $turn_id,
                fe_score: $fe_score
            })
        """, {
            "id": contemplation_id,
            "timestamp": timestamp,
            "text": truncate(data["contemplation"]["text"], MAX_TEXT_LENGTH),
            "summary": truncate(data["contemplation"]["summary"], MAX_SUMMARY_LENGTH),
            "affect_json": affect_json,
            "session_key": session_key,
            "conversation_id": conversation_id,
            "turn_id": turn_id,
            "fe_score": fe_score
        })
        created_nodes.append(contemplation_id)
        
        # Insert output node
        conn.execute("""
            CREATE (n:MemoryNode {
                id: $id,
                timestamp: $timestamp,
                layer: 'output',
                text: $text,
                summary: $summary,
                who: 'self',
                affect_json: $affect_json,
                session_key: $session_key,
                conversation_id: $conversation_id,
                turn_id: $turn_id,
                fe_score: $fe_score
            })
        """, {
            "id": output_id,
            "timestamp": timestamp,
            "text": truncate(data["output"]["text"], MAX_TEXT_LENGTH),
            "summary": truncate(data["output"]["summary"], MAX_SUMMARY_LENGTH),
            "affect_json": affect_json,
            "session_key": session_key,
            "conversation_id": conversation_id,
            "turn_id": turn_id,
            "fe_score": fe_score
        })
        created_nodes.append(output_id)
        
        # Create edges: input → contemplation → output
        conn.execute("""
            MATCH (a:MemoryNode {id: $source}), (b:MemoryNode {id: $target})
            CREATE (a)-[:relates_to {relation: 'triggered', weight: 1.0}]->(b)
        """, {"source": input_id, "target": contemplation_id})
        
        conn.execute("""
            MATCH (a:MemoryNode {id: $source}), (b:MemoryNode {id: $target})
            CREATE (a)-[:relates_to {relation: 'produced', weight: 1.0}]->(b)
        """, {"source": contemplation_id, "target": output_id})
        
        conn.execute("""
            MATCH (a:MemoryNode {id: $source}), (b:MemoryNode {id: $target})
            CREATE (a)-[:relates_to {relation: 'responded_to', weight: 1.0}]->(b)
        """, {"source": output_id, "target": input_id})
        
        # Create turn
        conn.execute("""
            CREATE (t:Turn {
                turn_id: $turn_id,
                timestamp: $timestamp,
                affect_json: $affect_json,
                input_node_id: $input_id,
                contemplation_node_id: $contemplation_id,
                output_node_id: $output_id
            })
        """, {
            "turn_id": turn_id,
            "timestamp": timestamp,
            "affect_json": affect_json,
            "input_id": input_id,
            "contemplation_id": contemplation_id,
            "output_id": output_id
        })
        
        print(f"stored:{input_id},{contemplation_id},{output_id}")
        return True
        
    except Exception as e:
        # AUDIT FIX: Attempt cleanup of partially created nodes (Issue #2)
        print(f"error:{e}", file=sys.stderr)
        import traceback
        traceback.print_exc(file=sys.stderr)
        
        # Try to clean up any nodes that were created before the failure
        if created_nodes:
            print(f"[ladybug_store] Attempting cleanup of {len(created_nodes)} partial nodes...", file=sys.stderr)
            for node_id in created_nodes:
                try:
                    conn.execute("MATCH (n:MemoryNode {id: $id}) DETACH DELETE n", {"id": node_id})
                except Exception as cleanup_err:
                    print(f"[ladybug_store] Cleanup failed for node {node_id}: {cleanup_err}", file=sys.stderr)
        
        return False
    finally:
        try:
            conn.close()
        except:
            pass


def health_check() -> dict:
    """Check LadybugDB health."""
    if not LADYBUG_AVAILABLE:
        return {"ok": False, "error": "real_ladybug not installed"}
    
    if not os.path.exists(LADYBUG_DB):
        return {"ok": False, "error": f"database not found at {LADYBUG_DB}"}
    
    try:
        db = lb.Database(LADYBUG_DB)
        conn = lb.Connection(db)
        
        result = conn.execute("MATCH (n:MemoryNode) RETURN count(n) as count")
        node_count = 0
        for row in result:
            node_count = row[0]
        
        result = conn.execute("MATCH ()-[r:relates_to]->() RETURN count(r) as count")
        edge_count = 0
        for row in result:
            edge_count = row[0]
        
        conn.close()
        
        return {
            "ok": True,
            "stats": {
                "nodes": node_count,
                "edges": edge_count,
                "db_path": LADYBUG_DB,
                "db_size_mb": round(os.path.getsize(LADYBUG_DB) / (1024 * 1024), 2)
            }
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: ladybug_store.py <data_file.json> | health", file=sys.stderr)
        sys.exit(1)
    
    if sys.argv[1] == "health":
        import json
        print(json.dumps(health_check(), indent=2))
        sys.exit(0)
    
    success = store_memory(sys.argv[1])
    sys.exit(0 if success else 1)
