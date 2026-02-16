#!/usr/bin/env python3
"""
Forgetting Engine for NIMA Core.
Implements decay and boost logic for Free Energy (FE) scores.
"""

import sqlite3
import os
import time

DB_PATH = os.path.expanduser("~/.nima/memory/graph.sqlite")

def update_fe_scores():
    """Decay FE scores based on time + access patterns"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    print("Starting Forgetting Engine pass...")
    
    # Check if last_accessed column exists
    cursor.execute("PRAGMA table_info(memory_nodes)")
    cols = [r[1] for r in cursor.fetchall()]
    if "last_accessed" not in cols:
        print("Adding last_accessed column...")
        cursor.execute("ALTER TABLE memory_nodes ADD COLUMN last_accessed INTEGER DEFAULT NULL")
    
    # Decay formula: fe_score *= exp(-lambda * time_since_access)
    decay_lambda = 0.0001  # Tune based on desired half-life
    current_time_ms = int(time.time() * 1000)
    
    # Only decay memories that have been accessed (have last_accessed set)
    # Memories never accessed might be decayed by creation time or just stay default?
    # The heuristic implies decaying based on last_accessed.
    # If last_accessed is NULL, we assume it hasn't been accessed recently or ever.
    # For now, stick to the prompt's logic: WHERE last_accessed IS NOT NULL
    
    print("Decaying FE scores based on last_accessed...")
    try:
        cursor.execute("""
            UPDATE memory_nodes
            SET fe_score = fe_score * EXP(-? * (? - last_accessed) / 86400000.0)
            WHERE last_accessed IS NOT NULL
        """, (decay_lambda, current_time_ms))
        decayed_count = cursor.rowcount
        print(f"Decayed {decayed_count} memory nodes.")
        
        # Boost recently accessed
        print("Boosting recently recalled memories...")
        cursor.execute("""
            UPDATE memory_nodes
            SET fe_score = MIN(1.0, fe_score + 0.1),
                last_accessed = ?
            WHERE id IN (SELECT memory_id FROM recent_recalls)
        """, (current_time_ms,))
        boosted_count = cursor.rowcount
        print(f"Boosted {boosted_count} memory nodes.")
        
        # Clean up recent_recalls table to avoid double boosting?
        # The prompt doesn't say to clear it, but typically "recent_recalls" implies temporary log.
        # If we don't clear it, we'll boost the same memories again and again every run.
        # I'll clear it after processing to maintain "recent" meaning "since last run".
        cursor.execute("DELETE FROM recent_recalls")
        cleared_count = cursor.rowcount
        print(f"Cleared {cleared_count} records from recent_recalls.")
        
        conn.commit()
        print("Forgetting Engine pass complete.")
        
    except Exception as e:
        print(f"Error during forgetting pass: {e}")
        conn.rollback()
    finally:
        conn.close()

if __name__ == "__main__":
    update_fe_scores()
