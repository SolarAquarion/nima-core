import sqlite3
import os

DB_PATH = os.path.expanduser("~/.nima/memory/graph.sqlite")

def migrate():
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    # Check if last_accessed exists
    cursor.execute("PRAGMA table_info(memory_nodes)")
    cols = [r[1] for r in cursor.fetchall()]
    
    if "last_accessed" not in cols:
        print("Adding last_accessed column...")
        cursor.execute("ALTER TABLE memory_nodes ADD COLUMN last_accessed INTEGER DEFAULT NULL")
    else:
        print("last_accessed column already exists.")
        
    # Check if recent_recalls exists
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='recent_recalls'")
    if not cursor.fetchone():
        print("Creating recent_recalls table...")
        cursor.execute("""
            CREATE TABLE recent_recalls (
                memory_id INTEGER,
                timestamp INTEGER,
                FOREIGN KEY(memory_id) REFERENCES memory_nodes(id)
            )
        """)
        # Index for faster lookup
        cursor.execute("CREATE INDEX idx_recent_recalls_memory_id ON recent_recalls(memory_id)")
    else:
        print("recent_recalls table already exists.")
        
    conn.commit()
    conn.close()
    print("Migration complete.")

if __name__ == "__main__":
    migrate()
