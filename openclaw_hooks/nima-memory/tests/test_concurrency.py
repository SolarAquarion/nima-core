import sqlite3
import threading
import time
import uuid
import os
import sys

# Adjusted DB path for test
DB_PATH = "test_memory.sqlite"

def init_db():
    if os.path.exists(DB_PATH):
        try:
            os.remove(DB_PATH)
            if os.path.exists(DB_PATH + "-wal"): os.remove(DB_PATH + "-wal")
            if os.path.exists(DB_PATH + "-shm"): os.remove(DB_PATH + "-shm")
        except:
            pass
    
    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE memory_nodes (id INTEGER PRIMARY KEY, turn_id TEXT, layer TEXT, content TEXT)")
    # The crucial constraint
    db.execute("CREATE UNIQUE INDEX idx_nodes_turn_layer_unique ON memory_nodes(turn_id, layer)")
    db.commit()
    db.close()

def worker(turn_id, layer, content):
    try:
        # Simulate slight delay to increase contention chance
        time.sleep(0.01)
        db = sqlite3.connect(DB_PATH, timeout=5.0)
        db.execute("INSERT INTO memory_nodes (turn_id, layer, content) VALUES (?, ?, ?)", (turn_id, layer, content))
        db.commit()
        db.close()
        return True
    except sqlite3.IntegrityError:
        return "Constraint Violation"
    except Exception as e:
        return f"Error: {str(e)}"

def test_duplicates():
    print("Testing Duplicates...")
    init_db()
    turn_id = "turn_123"
    
    # First write
    res1 = worker(turn_id, "input", "hello")
    print(f"Write 1: {res1}")
    
    # Second write (duplicate)
    res2 = worker(turn_id, "input", "world")
    print(f"Write 2: {res2}")
    
    if res2 == "Constraint Violation":
        print("✅ Unique constraint works")
    else:
        print("❌ Unique constraint failed")

def test_concurrent_writes():
    print("\nTesting Concurrent Writes (10 threads * 10 writes)...")
    init_db()
    
    threads = []
    errors = []
    
    def run_batch():
        for i in range(10):
            turn_id = f"turn_{uuid.uuid4()}"
            res = worker(turn_id, "input", f"content_{i}")
            if res is not True:
                errors.append(res)

    start_time = time.time()
    
    # Launch 10 threads simulating concurrent backend processes
    for i in range(10):
        t = threading.Thread(target=run_batch)
        threads.append(t)
        t.start()
        
    for t in threads:
        t.join()
        
    duration = time.time() - start_time
    print(f"Time: {duration:.2f}s")
    
    if len(errors) == 0:
        print(f"✅ Completed 100 writes with 0 errors")
    else:
        print(f"❌ Completed with {len(errors)} errors: {errors[0]}")

if __name__ == "__main__":
    test_duplicates()
    test_concurrent_writes()
    # Cleanup
    try:
        if os.path.exists(DB_PATH):
            os.remove(DB_PATH)
            if os.path.exists(DB_PATH + "-wal"): os.remove(DB_PATH + "-wal")
            if os.path.exists(DB_PATH + "-shm"): os.remove(DB_PATH + "-shm")
    except:
        pass
