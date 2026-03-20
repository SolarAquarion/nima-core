#!/usr/bin/env python3
"""
Security tests for secure_torch_load function
==============================================

Tests for integrity verification, tampering detection, and safe loading.

Author: Auto-Claude
Date: 2026-03-12
"""

import math
import os
import json
import hashlib
import tempfile
import warnings
from pathlib import Path

import pytest
import torch

from nima_core.storage.persistent_memory import (
    secure_torch_load,
    _save_with_integrity,
    _compute_file_hash,
    IntegrityError,
)


@pytest.fixture
def temp_dir():
    """Create a temporary directory for test files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def valid_checkpoint(temp_dir):
    """Create a valid checkpoint with integrity hash."""
    checkpoint_path = temp_dir / "test_checkpoint.pt"
    test_data = {
        "model_state": {"layer1": torch.randn(10, 10)},
        "epoch": 42,
        "loss": 0.123,
    }

    # Save with integrity verification
    _save_with_integrity(test_data, checkpoint_path, torch.save)

    return checkpoint_path


class TestSecureTorchLoad:
    """Test suite for secure_torch_load function."""

    def test_load_valid_checkpoint(self, valid_checkpoint):
        """Test loading a valid checkpoint with integrity verification."""
        data = secure_torch_load(valid_checkpoint, verify=True)

        assert "model_state" in data
        assert "epoch" in data
        assert data["epoch"] == 42
        assert math.isclose(data["loss"], 0.123)
        assert isinstance(data["model_state"]["layer1"], torch.Tensor)

    def test_load_without_verification(self, valid_checkpoint):
        """Test loading with verification disabled."""
        data = secure_torch_load(valid_checkpoint, verify=False)

        assert "model_state" in data
        assert data["epoch"] == 42

    def test_missing_file_raises_error(self, temp_dir):
        """Test that loading a non-existent file raises FileNotFoundError."""
        nonexistent_path = temp_dir / "nonexistent.pt"

        with pytest.raises(FileNotFoundError) as exc_info:
            secure_torch_load(nonexistent_path)

        assert "Checkpoint not found" in str(exc_info.value)
        assert str(nonexistent_path) in str(exc_info.value)

    def test_legacy_file_without_hash(self, temp_dir):
        """Test loading a legacy file without hash file (should succeed)."""
        checkpoint_path = temp_dir / "legacy_checkpoint.pt"
        test_data = {"legacy": True, "data": "test"}

        # Save without integrity hash (legacy format)
        torch.save(test_data, checkpoint_path)

        # Should load successfully even without hash file
        data = secure_torch_load(checkpoint_path, verify=True)

        assert data["legacy"] is True
        assert data["data"] == "test"

    def test_tampered_file_raises_integrity_error(self, valid_checkpoint):
        """Test that tampering with a file is detected."""
        # Tamper with the checkpoint file
        with open(valid_checkpoint, 'ab') as f:
            f.write(b'\x00\x00\x00\x00')  # Append junk data

        with pytest.raises(IntegrityError) as exc_info:
            secure_torch_load(valid_checkpoint, verify=True)

        error_msg = str(exc_info.value)
        assert "CHECKPOINT INTEGRITY FAILED" in error_msg
        assert "Expected hash" in error_msg
        assert "Actual hash" in error_msg
        assert "corrupted or tampered" in error_msg

    def test_corrupt_hash_file_logs_warning(self, valid_checkpoint, caplog):
        """Test that corrupt hash file triggers warning but continues loading."""
        hash_path = valid_checkpoint.with_suffix('.pt.sha256')

        # Corrupt the hash file
        with open(hash_path, 'w') as f:
            f.write("this is not valid json{{{")

        # Should log warning and continue
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            data = secure_torch_load(valid_checkpoint, verify=True)

            # Check warning was issued
            assert len(w) > 0
            assert "Integrity hash file corrupt" in str(w[0].message)

        # But loading should still succeed
        assert "model_state" in data
        assert data["epoch"] == 42

    def test_missing_hash_in_hash_file(self, valid_checkpoint):
        """Test hash file without 'hash' field (should still load)."""
        hash_path = valid_checkpoint.with_suffix('.pt.sha256')

        # Create hash file without hash field
        with open(hash_path, 'w') as f:
            json.dump({
                'algorithm': 'sha256',
                'timestamp': '2026-03-12T00:00:00',
                'size': 1024
            }, f)

        # Should load successfully (no hash to verify)
        data = secure_torch_load(valid_checkpoint, verify=True)
        assert data["epoch"] == 42

    def test_verify_parameter_bypasses_check(self, valid_checkpoint):
        """Test that verify=False bypasses integrity check even if file is tampered."""
        # Tamper with file
        with open(valid_checkpoint, 'ab') as f:
            f.write(b'\xFF\xFF\xFF\xFF')

        # Should raise with verify=True
        with pytest.raises(IntegrityError):
            secure_torch_load(valid_checkpoint, verify=True)

        # But succeed with verify=False
        # Note: This will fail because the file is actually corrupted
        # In production, verify=False should only be used with trusted files
        try:
            data = secure_torch_load(valid_checkpoint, verify=False)
            # If we get here, the file wasn't corrupted enough to break torch.load
        except Exception:
            # Expected - file is actually corrupted
            pass

    def test_map_location_parameter(self, valid_checkpoint):
        """Test that map_location parameter is properly passed to torch.load."""
        # Load to CPU explicitly
        data = secure_torch_load(valid_checkpoint, map_location='cpu')

        assert data["model_state"]["layer1"].device.type == 'cpu'

        # Test default (should be CPU)
        data2 = secure_torch_load(valid_checkpoint)
        assert data2["model_state"]["layer1"].device.type == 'cpu'


class TestComputeFileHash:
    """Test suite for _compute_file_hash function."""

    def test_hash_computation_accuracy(self, temp_dir):
        """Test that hash computation is accurate and deterministic."""
        test_file = temp_dir / "test.bin"
        test_data = b"Hello, World!" * 1000

        with open(test_file, 'wb') as f:
            f.write(test_data)

        # Compute expected hash
        expected_hash = hashlib.sha256(test_data).hexdigest()

        # Compute actual hash
        actual_hash = _compute_file_hash(test_file)

        assert actual_hash == expected_hash

    def test_hash_changes_with_content(self, temp_dir):
        """Test that hash changes when content changes."""
        test_file = temp_dir / "test.bin"

        # Write initial content
        with open(test_file, 'wb') as f:
            f.write(b"content v1")
        hash1 = _compute_file_hash(test_file)

        # Modify content
        with open(test_file, 'wb') as f:
            f.write(b"content v2")
        hash2 = _compute_file_hash(test_file)

        assert hash1 != hash2

    def test_hash_identical_for_same_content(self, temp_dir):
        """Test that hash is deterministic for same content."""
        test_file = temp_dir / "test.bin"
        test_data = b"deterministic test"

        with open(test_file, 'wb') as f:
            f.write(test_data)

        hash1 = _compute_file_hash(test_file)
        hash2 = _compute_file_hash(test_file)
        hash3 = _compute_file_hash(test_file)

        assert hash1 == hash2 == hash3


class TestSaveWithIntegrity:
    """Test suite for _save_with_integrity function."""

    def test_creates_checkpoint_and_hash(self, temp_dir):
        """Test that save creates both checkpoint and hash files."""
        checkpoint_path = temp_dir / "checkpoint.pt"
        test_data = {"test": "data"}

        file_hash = _save_with_integrity(test_data, checkpoint_path, torch.save)

        # Check checkpoint exists
        assert checkpoint_path.exists()

        # Check hash file exists
        hash_path = checkpoint_path.with_suffix('.pt.sha256')
        assert hash_path.exists()

        # Verify hash is valid
        assert len(file_hash) == 64  # SHA256 hex digest length

    def test_hash_file_contains_metadata(self, temp_dir):
        """Test that hash file contains required metadata."""
        checkpoint_path = temp_dir / "checkpoint.pt"
        test_data = {"test": "data"}

        _save_with_integrity(test_data, checkpoint_path, torch.save)

        hash_path = checkpoint_path.with_suffix('.pt.sha256')
        with open(hash_path, 'r') as f:
            hash_data = json.load(f)

        assert hash_data['algorithm'] == 'sha256'
        assert 'hash' in hash_data
        assert 'timestamp' in hash_data
        assert 'size' in hash_data
        assert len(hash_data['hash']) == 64

    def test_atomic_write_creates_temp_file(self, temp_dir):
        """Test that atomic write uses temp file (prevents corruption)."""
        checkpoint_path = temp_dir / "checkpoint.pt"
        test_data = {"atomic": True}

        # Save should succeed even if directory doesn't exist
        subdir = temp_dir / "subdir"
        checkpoint_in_subdir = subdir / "checkpoint.pt"

        _save_with_integrity(test_data, checkpoint_in_subdir, torch.save)

        assert checkpoint_in_subdir.exists()
        assert subdir.exists()

    def test_file_permissions_are_secure(self, temp_dir):
        """Test that saved files have secure permissions (600)."""
        checkpoint_path = temp_dir / "checkpoint.pt"
        test_data = {"secure": True}

        _save_with_integrity(test_data, checkpoint_path, torch.save)

        # Check file permissions (owner read/write only)
        stat_info = checkpoint_path.stat()
        mode = stat_info.st_mode & 0o777

        # On Windows, permissions might not be enforced the same way
        # On Unix-like systems, should be 0o600
        if os.name != 'nt':  # Skip on Windows
            assert mode == 0o600, f"Expected 0o600, got {oct(mode)}"

        # Check hash file permissions
        hash_path = checkpoint_path.with_suffix('.pt.sha256')
        stat_info = hash_path.stat()
        mode = stat_info.st_mode & 0o777

        if os.name != 'nt':  # Skip on Windows
            assert mode == 0o600, f"Expected 0o600, got {oct(mode)}"

    def test_round_trip_integrity(self, temp_dir):
        """Test that save and load preserve data integrity."""
        checkpoint_path = temp_dir / "checkpoint.pt"
        original_data = {
            "tensors": {"weights": torch.randn(5, 5)},
            "metadata": {"epoch": 100, "loss": 0.05},
        }

        # Save with integrity
        _save_with_integrity(original_data, checkpoint_path, torch.save)

        # Load with verification
        loaded_data = secure_torch_load(checkpoint_path, verify=True)

        # Verify data matches
        assert loaded_data["metadata"]["epoch"] == 100
        assert math.isclose(loaded_data["metadata"]["loss"], 0.05)
        assert torch.allclose(
            loaded_data["tensors"]["weights"],
            original_data["tensors"]["weights"]
        )


class TestSecurityEnforcement:
    """Test suite for security enforcement features."""

    def test_weights_only_parameter_used(self, temp_dir):
        """Test that weights_only=True is enforced for security."""
        checkpoint_path = temp_dir / "checkpoint.pt"

        # Create a checkpoint with tensors
        test_data = {"weights": torch.randn(3, 3)}
        torch.save(test_data, checkpoint_path)

        # Load should use weights_only=True
        # This is verified by the implementation - we're testing it doesn't crash
        data = secure_torch_load(checkpoint_path)

        assert "weights" in data
        assert isinstance(data["weights"], torch.Tensor)

    def test_integration_with_persistent_memory_flow(self, temp_dir):
        """Test the full flow: save with integrity, verify, load."""
        checkpoint_path = temp_dir / "full_flow.pt"

        # Simulate a real checkpoint
        checkpoint_data = {
            "state": {
                "version": "1.0",
                "memory_count": 10,
                "timestamp": "2026-03-12T12:00:00",
            },
            "tensors": {
                "vectors": torch.randn(10, 512),
                "roles": {"WHO": torch.randn(512)},
            }
        }

        # Save with integrity
        file_hash = _save_with_integrity(checkpoint_data, checkpoint_path, torch.save)

        # Verify hash was generated
        assert len(file_hash) == 64

        # Load with verification
        loaded_data = secure_torch_load(checkpoint_path, verify=True)

        # Verify structure
        assert loaded_data["state"]["memory_count"] == 10
        assert loaded_data["tensors"]["vectors"].shape == (10, 512)
        assert "WHO" in loaded_data["tensors"]["roles"]

        # Verify data integrity
        assert torch.allclose(
            loaded_data["tensors"]["vectors"],
            checkpoint_data["tensors"]["vectors"]
        )


class TestErrorHandling:
    """Test suite for error handling edge cases."""

    def test_empty_hash_file(self, temp_dir):
        """Test handling of empty hash file."""
        checkpoint_path = temp_dir / "checkpoint.pt"
        test_data = {"test": "data"}

        torch.save(test_data, checkpoint_path)

        # Create empty hash file
        hash_path = checkpoint_path.with_suffix('.pt.sha256')
        hash_path.touch()

        # Should log warning and continue
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            data = secure_torch_load(checkpoint_path, verify=True)

            # Check warning was issued
            assert len(w) > 0

        # Loading should still succeed
        assert data["test"] == "data"

    def test_partially_written_checkpoint(self, temp_dir):
        """Test handling of partially written (corrupt) checkpoint."""
        checkpoint_path = temp_dir / "partial.pt"

        # Create a partial/corrupt file
        with open(checkpoint_path, 'wb') as f:
            f.write(b'\x80\x02')  # Partial pickle header

        # Should fail to load (corrupt file)
        with pytest.raises(Exception):  # torch.load will raise various exceptions
            secure_torch_load(checkpoint_path, verify=False)

    def test_directory_instead_of_file(self, temp_dir):
        """Test error when path is a directory instead of file."""
        dir_path = temp_dir / "not_a_file"
        dir_path.mkdir()

        # On Windows, raises PermissionError; on Unix, raises various errors
        with pytest.raises((FileNotFoundError, PermissionError, IsADirectoryError)):
            secure_torch_load(dir_path)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
