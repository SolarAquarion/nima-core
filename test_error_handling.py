#!/usr/bin/env python3
"""
Test comprehensive error handling in sparse_block_memory.py

Tests:
1. Corrupted JSON file
2. Tampered hash file
3. Missing hash file (warning, not error)
4. Invalid HMAC signature
"""

import os
import sys
import json
import tempfile
from pathlib import Path

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).parent))

from nima_core.cognition.sparse_block_memory import (
    SparseBlockMemory,
    SparseBlockConfig,
    IntegrityError
)


def test_corrupted_json_file():
    """Test that corrupted JSON file raises IntegrityError."""
    print("\n" + "="*70)
    print("TEST 1: Corrupted JSON file")
    print("="*70)

    with tempfile.TemporaryDirectory() as tmpdir:
        filepath = Path(tmpdir) / "corrupted.json"

        # Write invalid JSON
        with open(filepath, 'w') as f:
            f.write('{"config": {"block_dim": 500}, "invalid json here...}')

        memory = SparseBlockMemory(SparseBlockConfig())

        try:
            memory.safe_load(str(filepath), verify=False)
            print("❌ FAILED: Should have raised IntegrityError for corrupted JSON")
            return False
        except IntegrityError as e:
            print(f"✅ PASSED: Correctly raised IntegrityError")
            print(f"   Error message: {str(e)[:100]}...")
            return True
        except Exception as e:
            print(f"❌ FAILED: Raised wrong exception type: {type(e).__name__}")
            print(f"   Error: {e}")
            return False


def test_tampered_hash_file():
    """Test that tampered hash file raises IntegrityError."""
    print("\n" + "="*70)
    print("TEST 2: Tampered hash file")
    print("="*70)

    with tempfile.TemporaryDirectory() as tmpdir:
        filepath = Path(tmpdir) / "memory.json"

        # Create a valid memory file first
        memory = SparseBlockMemory(SparseBlockConfig())
        memory.store(who="Alice", what="test", where="here", context="test memory")
        memory.safe_save(str(filepath))

        # Now tamper with the data file (change content)
        with open(filepath, 'r') as f:
            data = json.load(f)
        data['stats']['total_memories'] = 999  # Tamper
        with open(filepath, 'w') as f:
            json.dump(data, f)

        # Try to load - should fail hash check
        memory2 = SparseBlockMemory(SparseBlockConfig())
        try:
            memory2.safe_load(str(filepath), verify=True)
            print("❌ FAILED: Should have raised IntegrityError for tampered file")
            return False
        except IntegrityError as e:
            if "INTEGRITY FAILED" in str(e) or "hash" in str(e).lower():
                print(f"✅ PASSED: Correctly detected tampering")
                print(f"   Error message: {str(e)[:100]}...")
                return True
            else:
                print(f"❌ FAILED: Wrong error message: {e}")
                return False
        except Exception as e:
            print(f"❌ FAILED: Raised wrong exception type: {type(e).__name__}")
            print(f"   Error: {e}")
            return False


def test_missing_hash_file():
    """Test that missing hash file shows warning but still loads (legacy file)."""
    print("\n" + "="*70)
    print("TEST 3: Missing hash file (legacy file)")
    print("="*70)

    with tempfile.TemporaryDirectory() as tmpdir:
        filepath = Path(tmpdir) / "memory.json"

        # Create a valid memory file first
        memory = SparseBlockMemory(SparseBlockConfig())
        memory.store(who="Alice", what="test", where="here", context="test memory")
        memory.safe_save(str(filepath))

        # Remove hash file
        hash_path = filepath.with_suffix('.json.sha256')
        os.remove(hash_path)

        # Try to load - should succeed with warning
        memory2 = SparseBlockMemory(SparseBlockConfig())
        try:
            memory2.safe_load(str(filepath), verify=True)
            print(f"✅ PASSED: Successfully loaded legacy file without hash")
            print(f"   Loaded {len(memory2.memory_vectors)} memories")
            return True
        except Exception as e:
            print(f"❌ FAILED: Should have loaded legacy file")
            print(f"   Error: {e}")
            return False


def test_invalid_hmac_signature():
    """Test that invalid HMAC signature raises IntegrityError."""
    print("\n" + "="*70)
    print("TEST 4: Invalid HMAC signature")
    print("="*70)

    with tempfile.TemporaryDirectory() as tmpdir:
        filepath = Path(tmpdir) / "memory.json"

        # Create a valid memory file first
        memory = SparseBlockMemory(SparseBlockConfig())
        memory.store(who="Alice", what="test", where="here", context="test memory")
        memory.safe_save(str(filepath))

        # Tamper with HMAC signature in hash file
        hash_path = filepath.with_suffix('.json.sha256')
        with open(hash_path, 'r') as f:
            hash_data = json.load(f)

        # Tamper with HMAC
        hash_data['hmac_signature'] = 'deadbeef' * 8  # Invalid signature

        with open(hash_path, 'w') as f:
            json.dump(hash_data, f)

        # Try to load - should fail HMAC check
        memory2 = SparseBlockMemory(SparseBlockConfig())
        try:
            memory2.safe_load(str(filepath), verify=True)
            print("❌ FAILED: Should have raised IntegrityError for invalid HMAC")
            return False
        except IntegrityError as e:
            if "HMAC" in str(e):
                print(f"✅ PASSED: Correctly detected invalid HMAC signature")
                print(f"   Error message: {str(e)[:100]}...")
                return True
            else:
                print(f"❌ FAILED: Wrong error message (should mention HMAC): {e}")
                return False
        except Exception as e:
            print(f"❌ FAILED: Raised wrong exception type: {type(e).__name__}")
            print(f"   Error: {e}")
            return False


def test_corrupted_hash_file():
    """Test that corrupted hash file (invalid JSON) raises IntegrityError."""
    print("\n" + "="*70)
    print("TEST 5: Corrupted hash file (invalid JSON)")
    print("="*70)

    with tempfile.TemporaryDirectory() as tmpdir:
        filepath = Path(tmpdir) / "memory.json"

        # Create a valid memory file first
        memory = SparseBlockMemory(SparseBlockConfig())
        memory.store(who="Alice", what="test", where="here", context="test memory")
        memory.safe_save(str(filepath))

        # Corrupt the hash file
        hash_path = filepath.with_suffix('.json.sha256')
        with open(hash_path, 'w') as f:
            f.write('{"invalid json here...')

        # Try to load - should fail
        memory2 = SparseBlockMemory(SparseBlockConfig())
        try:
            memory2.safe_load(str(filepath), verify=True)
            print("❌ FAILED: Should have raised IntegrityError for corrupted hash file")
            return False
        except IntegrityError as e:
            if "HASH FILE CORRUPTED" in str(e) or "HASH FILE INVALID" in str(e):
                print(f"✅ PASSED: Correctly detected corrupted hash file")
                print(f"   Error message: {str(e)[:100]}...")
                return True
            else:
                print(f"❌ FAILED: Wrong error message: {e}")
                return False
        except Exception as e:
            print(f"❌ FAILED: Raised wrong exception type: {type(e).__name__}")
            print(f"   Error: {e}")
            return False


def main():
    """Run all tests."""
    print("\n" + "="*70)
    print("COMPREHENSIVE ERROR HANDLING TEST SUITE")
    print("sparse_block_memory.py")
    print("="*70)

    tests = [
        test_corrupted_json_file,
        test_tampered_hash_file,
        test_missing_hash_file,
        test_invalid_hmac_signature,
        test_corrupted_hash_file,
    ]

    results = []
    for test_func in tests:
        try:
            result = test_func()
            results.append(result)
        except Exception as e:
            print(f"\n❌ EXCEPTION in {test_func.__name__}: {e}")
            import traceback
            traceback.print_exc()
            results.append(False)

    # Summary
    print("\n" + "="*70)
    print("TEST SUMMARY")
    print("="*70)
    passed = sum(results)
    total = len(results)
    print(f"Passed: {passed}/{total}")

    if passed == total:
        print("\n🎉 ALL TESTS PASSED!")
        return 0
    else:
        print(f"\n⚠️  {total - passed} tests failed")
        return 1


if __name__ == "__main__":
    sys.exit(main())
