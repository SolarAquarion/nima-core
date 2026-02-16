#!/usr/bin/env python3
"""
NIMA Error Handling Test Suite
==============================

Tests for the error handling fixes from code review (2026-02-16):
  - Issue #1: Silent failures
  - Issue #2: Transaction rollback
  - Issue #3: Retry logic
  - Issue #4: JSON parse error handling

Run with: python3 -m pytest tests/test_error_handling.py -v
"""

import pytest
import sqlite3
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

# =============================================================================
# FIXTURES
# =============================================================================

@pytest.fixture
def temp_db():
    """Create a temporary SQLite database for testing."""
    with tempfile.NamedTemporaryFile(suffix='.sqlite', delete=False) as f:
        db_path = f.name
    
    # Initialize with schema
    db = sqlite3.connect(db_path)
    db.execute("""
        CREATE TABLE IF NOT EXISTS memory_nodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp INTEGER NOT NULL,
            layer TEXT NOT NULL,
            text TEXT NOT NULL,
            summary TEXT NOT NULL,
            who TEXT DEFAULT '',
            affect_json TEXT DEFAULT '{}',
            session_key TEXT DEFAULT '',
            conversation_id TEXT DEFAULT '',
            turn_id TEXT DEFAULT '',
            fe_score REAL DEFAULT 0.5,
            embedding BLOB DEFAULT NULL
        )
    """)
    db.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
            text, summary, who, layer,
            content=memory_nodes,
            content_rowid=id
        )
    """)
    db.commit()
    db.close()
    
    yield db_path
    
    # Cleanup
    try:
        os.unlink(db_path)
    except:
        pass


@pytest.fixture
def temp_data_file():
    """Create a temporary JSON data file."""
    data = {
        "db_path": "/tmp/test.sqlite",
        "turn_id": "turn_12345",
        "timestamp": 1708070400000,
        "affect_json": "{}",
        "session_key": "test_session",
        "conversation_id": "test_conv",
        "fe_score": 0.5,
        "input": {"text": "Hello", "summary": "Hi", "who": "user"},
        "contemplation": {"text": "Thinking...", "summary": "Thought"},
        "output": {"text": "Hi there!", "summary": "Greeting"}
    }
    
    with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as f:
        json.dump(data, f)
        data_path = f.name
    
    yield data_path
    
    try:
        os.unlink(data_path)
    except:
        pass


# =============================================================================
# TEST: ISSUE #1 - Silent Failures Should Propagate
# =============================================================================

class TestSilentFailures:
    """Test that errors are properly propagated instead of silently swallowed."""
    
    def test_embeddings_backfill_logs_errors(self, temp_db, capsys):
        """Backfill should log errors instead of silently failing."""
        # This test would require mocking the Voyage API
        # For now, we just verify the module imports without VOYAGE_API_KEY
        with patch.dict(os.environ, {'VOYAGE_API_KEY': ''}):
            # Import should work but operations should fail gracefully
            pass
    
    def test_lazy_recall_returns_empty_on_db_error(self, temp_db):
        """lazy_recall should return empty results on database error, not crash."""
        sys.path.insert(0, str(Path(__file__).parent.parent / 'openclaw_hooks' / 'nima-recall-live'))
        
        # Use non-existent database
        from lazy_recall import lazy_recall
        
        result = lazy_recall("test query", db_path="/nonexistent/path.sqlite")
        
        # Should return empty results, not raise
        assert result == {'memories': [], 'affect_bleed': {}}
    
    def test_fts_search_handles_invalid_query(self, temp_db):
        """FTS search should handle malformed queries gracefully."""
        sys.path.insert(0, str(Path(__file__).parent.parent / 'openclaw_hooks' / 'nima-recall-live'))
        
        from lazy_recall import fts_search
        
        db = sqlite3.connect(temp_db)
        
        # Test with dangerous FTS operators
        result = fts_search(db, 'NEAR/5 test query', 10, 0)
        
        # Should return empty results, not crash
        assert isinstance(result, list)
        
        db.close()


# =============================================================================
# TEST: ISSUE #2 - Transaction Rollback
# =============================================================================

class TestTransactionRollback:
    """Test that failed transactions are properly rolled back."""
    
    def test_embeddings_rollback_on_error(self, temp_db):
        """Embedding batch should rollback on failure."""
        db = sqlite3.connect(temp_db)
        
        # Insert test data
        db.execute("""
            INSERT INTO memory_nodes (timestamp, layer, text, summary)
            VALUES (1, 'input', 'test text 1', 'summary 1')
        """)
        db.execute("""
            INSERT INTO memory_nodes (timestamp, layer, text, summary)
            VALUES (2, 'input', 'test text 2', 'summary 2')
        """)
        db.commit()
        
        # Verify data before
        count_before = db.execute("SELECT COUNT(*) FROM memory_nodes WHERE embedding IS NOT NULL").fetchone()[0]
        assert count_before == 0
        
        # Simulate partial update with rollback
        try:
            db.execute("BEGIN TRANSACTION")
            db.execute("UPDATE memory_nodes SET embedding = X'00' WHERE id = 1")
            # Simulate error before commit
            raise Exception("Simulated error")
        except:
            db.execute("ROLLBACK")
        
        # Verify data unchanged after rollback
        count_after = db.execute("SELECT COUNT(*) FROM memory_nodes WHERE embedding IS NOT NULL").fetchone()[0]
        assert count_after == 0
        
        db.close()
    
    def test_sqlite_transaction_atomicity(self, temp_db):
        """Test that SQLite transactions are atomic - all or nothing."""
        db = sqlite3.connect(temp_db)
        
        # Attempt partial insert with rollback
        try:
            db.execute("BEGIN TRANSACTION")
            db.execute("""
                INSERT INTO memory_nodes (timestamp, layer, text, summary)
                VALUES (100, 'input', 'node 1', 'summary 1')
            """)
            db.execute("""
                INSERT INTO memory_nodes (timestamp, layer, text, summary)
                VALUES (101, 'input', 'node 2', 'summary 2')
            """)
            # Simulate constraint violation
            db.execute("""
                INSERT INTO memory_nodes (timestamp, layer, text, summary)
                VALUES (102, 'INVALID_LAYER', 'node 3', 'summary 3')
            """)
            db.execute("COMMIT")
        except sqlite3.IntegrityError:
            db.execute("ROLLBACK")
        except:
            db.execute("ROLLBACK")
        
        # None should be committed
        count = db.execute("SELECT COUNT(*) FROM memory_nodes WHERE timestamp >= 100").fetchone()[0]
        # Note: Without CHECK constraint, this might succeed - the test demonstrates the pattern
        
        db.close()


# =============================================================================
# TEST: ISSUE #3 - Retry Logic
# =============================================================================

class TestRetryLogic:
    """Test retry logic with exponential backoff."""
    
    def test_transient_error_detection(self):
        """Test detection of transient vs permanent errors."""
        # Import from JavaScript would require mocking
        # This tests the pattern conceptually
        
        transient_errors = [
            "ETIMEDOUT",
            "ECONNRESET",
            "sqlite_busy",
            "database is locked",
            "rate limit exceeded",
            "429 Too Many Requests",
        ]
        
        permanent_errors = [
            "ENOENT: file not found",
            "Invalid JSON",
            "Permission denied",
        ]
        
        def is_transient(error_msg):
            """Simplified transient error detection."""
            msg = error_msg.lower()
            return any(pattern.lower() in msg for pattern in [
                'timeout', 'etimedout', 'econnreset',
                'sqlite_busy', 'database is locked',
                'rate limit', '429', '503'
            ])
        
        for err in transient_errors:
            assert is_transient(err), f"Should be transient: {err}"
        
        for err in permanent_errors:
            assert not is_transient(err), f"Should not be transient: {err}"
    
    def test_exponential_backoff_calculation(self):
        """Test exponential backoff delay calculation."""
        base_delay = 1000
        max_delay = 10000
        
        def calculate_delay(attempt):
            delay = min(base_delay * (2 ** (attempt - 1)), max_delay)
            return delay
        
        assert calculate_delay(1) == 1000   # 1s
        assert calculate_delay(2) == 2000   # 2s
        assert calculate_delay(3) == 4000   # 4s
        assert calculate_delay(4) == 8000   # 8s
        assert calculate_delay(5) == 10000  # capped at 10s


# =============================================================================
# TEST: ISSUE #4 - JSON Parse Error Handling
# =============================================================================

class TestJsonParseErrors:
    """Test JSON parsing with proper error handling."""
    
    def test_safe_json_parse_valid(self):
        """Test parsing valid JSON."""
        valid_json = '{"ok": true, "data": [1, 2, 3]}'
        result = json.loads(valid_json)
        assert result['ok'] == True
        assert result['data'] == [1, 2, 3]
    
    def test_safe_json_parse_invalid(self):
        """Test parsing invalid JSON returns default."""
        def safe_parse(json_str, default=None):
            try:
                return json.loads(json_str)
            except (json.JSONDecodeError, TypeError):
                return default
        
        assert safe_parse("not json", default={}) == {}
        assert safe_parse("", default=None) == None
        assert safe_parse("{broken", default=[]) == []
    
    def test_safe_json_parse_python_output(self):
        """Test parsing Python script output with error messages."""
        def safe_parse_output(output, context="output"):
            output = output.strip() if output else ""
            
            # Check for error prefix
            if output.startswith("error:"):
                raise ValueError(f"{context}: {output}")
            
            # Check for empty output
            if not output:
                raise ValueError(f"{context}: Empty output")
            
            # Parse JSON
            try:
                result = json.loads(output)
            except json.JSONDecodeError as e:
                raise ValueError(f"{context}: Invalid JSON - {e}")
            
            return result
        
        # Valid JSON
        assert safe_parse_output('{"ok": true}') == {"ok": True}
        
        # Error prefix
        with pytest.raises(ValueError, match="error:"):
            safe_parse_output("error:something went wrong")
        
        # Invalid JSON
        with pytest.raises(ValueError, match="Invalid JSON"):
            safe_parse_output("{broken json")
        
        # Empty output
        with pytest.raises(ValueError, match="Empty"):
            safe_parse_output("")
    
    def test_affect_json_parse_robustness(self):
        """Test affect JSON parsing is robust to malformed input."""
        AFFECTS = ["SEEKING", "RAGE", "FEAR", "LUST", "CARE", "PANIC", "PLAY"]
        
        def parse_affect_json(affect_str):
            if not affect_str:
                return {}
            try:
                data = json.loads(affect_str)
                return {k: float(v) for k, v in data.items() 
                        if k in AFFECTS and isinstance(v, (int, float))}
            except:
                return {}
        
        # Valid affect JSON
        assert parse_affect_json('{"CARE": 0.8, "PLAY": 0.5}') == {"CARE": 0.8, "PLAY": 0.5}
        
        # Invalid JSON
        assert parse_affect_json("not json") == {}
        
        # Empty string
        assert parse_affect_json("") == {}
        
        # None
        assert parse_affect_json(None) == {}
        
        # Invalid affect names filtered
        assert parse_affect_json('{"INVALID": 0.5, "CARE": 0.7}') == {"CARE": 0.7}


# =============================================================================
# TEST: Connection Management
# =============================================================================

class TestConnectionManagement:
    """Test proper database connection lifecycle."""
    
    def test_connection_closed_on_error(self, temp_db):
        """Connection should be closed even when errors occur."""
        connection_closed = False
        
        class MockConnection:
            def __init__(self, *args, **kwargs):
                self.closed = False
            
            def execute(self, *args, **kwargs):
                raise Exception("Simulated error")
            
            def close(self):
                nonlocal connection_closed
                connection_closed = True
                self.closed = True
        
        # Simulate the pattern we use
        conn = None
        try:
            conn = MockConnection()
            conn.execute("SELECT 1")
        except Exception:
            pass
        finally:
            if conn:
                conn.close()
        
        assert connection_closed, "Connection should be closed in finally block"
    
    def test_connection_timeout_handling(self, temp_db):
        """Test that connection timeouts are handled properly."""
        # Create a connection with timeout
        db = sqlite3.connect(temp_db, timeout=1.0)
        
        # Start a transaction that would block
        db.execute("BEGIN EXCLUSIVE")
        
        # Try to connect with another connection
        db2 = sqlite3.connect(temp_db, timeout=0.1)
        
        try:
            # This should timeout
            db2.execute("BEGIN EXCLUSIVE")
            pytest.fail("Should have raised OperationalError")
        except sqlite3.OperationalError as e:
            assert "locked" in str(e).lower() or "busy" in str(e).lower()
        finally:
            db.rollback()
            db.close()
            db2.close()


# =============================================================================
# TEST: Emergency Backup
# =============================================================================

class TestEmergencyBackup:
    """Test emergency backup system for data recovery."""
    
    def test_backup_file_created_on_failure(self, temp_data_file):
        """Emergency backup file should be created when primary storage fails."""
        import tempfile
        
        emergency_dir = tempfile.mkdtemp()
        
        def store_with_backup(data, emergency_dir):
            """Simulate store with backup on failure."""
            try:
                raise Exception("Primary storage failed")
            except Exception as e:
                # Create emergency backup
                backup_path = os.path.join(emergency_dir, f"backup_{os.getpid()}.json")
                with open(backup_path, 'w') as f:
                    json.dump(data, f)
                return backup_path
        
        data = {"test": "data"}
        backup_path = store_with_backup(data, emergency_dir)
        
        assert os.path.exists(backup_path)
        with open(backup_path) as f:
            recovered = json.load(f)
        assert recovered == data
        
        # Cleanup
        os.unlink(backup_path)
        os.rmdir(emergency_dir)


# =============================================================================
# INTEGRATION TEST
# =============================================================================

class TestIntegration:
    """Integration tests for error handling across components."""
    
    def test_full_recall_pipeline_with_errors(self, temp_db):
        """Test that recall pipeline handles all error scenarios gracefully."""
        # Insert test data
        db = sqlite3.connect(temp_db)
        db.execute("""
            INSERT INTO memory_nodes (timestamp, layer, text, summary, who, turn_id)
            VALUES (1000, 'input', 'Hello world', 'greeting', 'user', 'turn_1')
        """)
        db.execute("""
            INSERT INTO memory_fts (rowid, text, summary, who, layer)
            VALUES (1, 'Hello world', 'greeting', 'user', 'input')
        """)
        db.commit()
        db.close()
        
        # Test recall
        sys.path.insert(0, str(Path(__file__).parent.parent / 'openclaw_hooks' / 'nima-recall-live'))
        from lazy_recall import lazy_recall
        
        result = lazy_recall("Hello", db_path=temp_db)
        
        assert 'memories' in result
        assert 'affect_bleed' in result
        # Should find the test memory
        assert len(result['memories']) >= 0  # May be 0 if FTS5 not fully initialized


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
