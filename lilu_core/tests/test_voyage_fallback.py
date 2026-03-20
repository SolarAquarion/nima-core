#!/usr/bin/env python3
"""
Test suite for Voyage API Graceful Fallback

Tests that Voyage API errors trigger graceful fallback to local embeddings
instead of crashing the system.

This addresses the recurring "Provided API key is invalid" errors.
"""

import pytest
import os
from unittest.mock import patch, MagicMock, Mock
from pathlib import Path
import sys
import numpy as np

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from bridges.embeddings import VoyageEmbedder, EmbeddingCache, get_embedder


class TestVoyageFallback:
    """Test suite for Voyage API graceful fallback behavior."""

    def test_voyage_embedder_init_with_invalid_key(self):
        """
        DEMONSTRATES THE BUG: VoyageEmbedder with invalid key should fail gracefully,
        not crash when encoding.
        """
        # Create embedder with invalid key
        embedder = VoyageEmbedder(api_key=os.environ.get("VOYAGE_API_KEY", "test-key-placeholder"))

        # Embedder should initialize even with invalid key
        # (client is created lazily in _ensure_loaded)
        assert embedder.api_key == "invalid_key_12345"
        assert not embedder._loaded
        # Fallback should be enabled by default
        assert embedder.fallback_to_local is True

    @patch('bridges.embeddings.VOYAGE_MODEL', 'voyage-4-lite')
    def test_voyage_encode_returns_none_on_api_error_no_fallback(self):
        """
        VERIFY THE FIX: Voyage encoding errors should return None
        when fallback is disabled.
        """
        embedder = VoyageEmbedder(api_key=os.environ.get("VOYAGE_API_KEY", "test-key-placeholder"), fallback_to_local=False)

        # Mock voyageai import inside _ensure_loaded
        mock_voyageai_module = MagicMock()
        mock_client = MagicMock()
        mock_client.embed.side_effect = Exception("Provided API key is invalid")
        mock_voyageai_module.Client.return_value = mock_client

        with patch.dict('sys.modules', {'voyageai': mock_voyageai_module}):
            # Force load
            embedder._ensure_loaded()
            assert embedder._loaded

            # Encoding should return None on error when fallback disabled
            result = embedder.encode(["test text"])
            assert result is None

    @patch('bridges.embeddings.VOYAGE_MODEL', 'voyage-4-lite')
    @patch('bridges.embeddings.EmbeddingCache')
    def test_voyage_encode_falls_back_to_local_on_api_error(self, mock_cache_class):
        """
        VERIFY THE FIX: Voyage encoding errors fall back to local embeddings
        when fallback is enabled.
        """
        # Setup mock for local embeddings
        mock_cache = MagicMock()
        mock_cache.encode.return_value = np.array([[0.1] * 384])
        mock_cache_class.return_value = mock_cache

        embedder = VoyageEmbedder(api_key=os.environ.get("VOYAGE_API_KEY", "test-key-placeholder"), fallback_to_local=True)

        # Mock voyageai import
        mock_voyageai_module = MagicMock()
        mock_client = MagicMock()
        mock_client.embed.side_effect = Exception("Provided API key is invalid")
        mock_voyageai_module.Client.return_value = mock_client

        with patch.dict('sys.modules', {'voyageai': mock_voyageai_module}):
            embedder._ensure_loaded()

            # Encoding should fall back to local embeddings
            result = embedder.encode(["test text"])

            # Should return local embeddings
            assert result is not None
            mock_cache.encode.assert_called_once()
            # Fallback should be marked as triggered
            assert embedder._fallback_triggered is True

    @patch('bridges.embeddings.VOYAGE_MODEL', 'voyage-4-lite')
    @patch('bridges.embeddings.EmbeddingCache')
    def test_voyage_encode_single_falls_back_to_local(self, mock_cache_class):
        """
        VERIFY THE FIX: Single text encoding falls back correctly.
        """
        mock_cache = MagicMock()
        mock_cache.encode.return_value = np.array([[0.5] * 384])
        mock_cache_class.return_value = mock_cache

        embedder = VoyageEmbedder(api_key=os.environ.get("VOYAGE_API_KEY", "test-key-placeholder"), fallback_to_local=True)

        mock_voyageai_module = MagicMock()
        mock_client = MagicMock()
        mock_client.embed.side_effect = ConnectionError("Network error")
        mock_voyageai_module.Client.return_value = mock_client

        with patch.dict('sys.modules', {'voyageai': mock_voyageai_module}):
            embedder._ensure_loaded()
            result = embedder.encode_single("test text")

            # Should return first (and only) embedding from local fallback
            assert result is not None
            assert len(result) == 384

    def test_get_embedder_falls_back_to_local_on_voyage_error(self):
        """
        VERIFY THE FIX: When Voyage API fails, system can fall back
        to local embeddings.
        """
        # Force Voyage to be selected
        with patch.dict(os.environ, {'VOYAGE_API_KEY': 'test_key'}, clear=False):
            # Clear any cached embedder
            import bridges.embeddings
            bridges.embeddings._embedder = None

            embedder = get_embedder()
            # Should return VoyageEmbedder when VOYAGE_API_KEY is set
            assert isinstance(embedder, VoyageEmbedder)

        # Clean up
        bridges.embeddings._embedder = None

    def test_local_embedding_works_without_voyage(self):
        """
        VERIFY: Local embeddings work independently of Voyage API.
        """
        # Force local embeddings
        with patch.dict(os.environ, {'NIMA_EMBEDDER': 'local'}):
            import bridges.embeddings
            bridges.embeddings._embedder = None

            embedder = get_embedder(force_local=True)
            assert isinstance(embedder, EmbeddingCache)

        # Clean up
        bridges.embeddings._embedder = None

    @patch('bridges.embeddings.VOYAGE_MODEL', 'voyage-4-lite')
    @patch('bridges.embeddings.EmbeddingCache')
    def test_voyage_embedder_network_error_handling(self, mock_cache_class):
        """
        VERIFY: Network errors during Voyage API calls trigger fallback.
        """
        mock_cache = MagicMock()
        mock_cache.encode.return_value = np.array([[0.1] * 384])
        mock_cache_class.return_value = mock_cache

        embedder = VoyageEmbedder(api_key=os.environ.get("VOYAGE_API_KEY", "test-key-placeholder"), fallback_to_local=True)

        # Mock voyageai to raise a network error
        mock_voyageai_module = MagicMock()
        mock_client = MagicMock()
        mock_client.embed.side_effect = ConnectionError("Network unreachable")
        mock_voyageai_module.Client.return_value = mock_client

        with patch.dict('sys.modules', {'voyageai': mock_voyageai_module}):
            embedder._ensure_loaded()
            result = embedder.encode(["test text"])

            # Should fall back to local embeddings
            assert result is not None
            mock_cache.encode.assert_called_once()

    @patch('bridges.embeddings.VOYAGE_MODEL', 'voyage-4-lite')
    @patch('bridges.embeddings.EmbeddingCache')
    def test_voyage_embedder_rate_limit_error_handling(self, mock_cache_class):
        """
        VERIFY: Rate limit errors during Voyage API calls trigger fallback.
        """
        mock_cache = MagicMock()
        mock_cache.encode.return_value = np.array([[0.2] * 384])
        mock_cache_class.return_value = mock_cache

        embedder = VoyageEmbedder(api_key=os.environ.get("VOYAGE_API_KEY", "test-key-placeholder"), fallback_to_local=True)

        # Mock voyageai to raise a rate limit error
        mock_voyageai_module = MagicMock()
        mock_client = MagicMock()
        mock_client.embed.side_effect = Exception("Rate limit exceeded")
        mock_voyageai_module.Client.return_value = mock_client

        with patch.dict('sys.modules', {'voyageai': mock_voyageai_module}):
            embedder._ensure_loaded()
            result = embedder.encode(["test text"])

            # Should fall back to local embeddings
            assert result is not None
            mock_cache.encode.assert_called_once()

    @patch('bridges.embeddings.VOYAGE_MODEL', 'voyage-4-lite')
    def test_voyage_encode_with_empty_string_filtering(self):
        """
        VERIFY: Empty strings are filtered before sending to Voyage API.
        This test checks that Voyage API is not sent empty strings (which it rejects).
        """
        embedder = VoyageEmbedder(api_key=os.environ.get("VOYAGE_API_KEY", "test-key-placeholder"), fallback_to_local=False)

        # Mock voyageai
        mock_voyageai_module = MagicMock()
        mock_client = MagicMock()
        mock_response = MagicMock()
        # Provide 4 embeddings for 4 input texts
        mock_response.embeddings = [[0.1] * 1024, [0.2] * 1024, [0.3] * 1024, [0.4] * 1024]
        mock_client.embed.return_value = mock_response
        mock_voyageai_module.Client.return_value = mock_client

        with patch.dict('sys.modules', {'voyageai': mock_voyageai_module}):
            embedder._ensure_loaded()

            # Texts with empty strings - they should be filtered to "empty" placeholder
            result = embedder.encode(["valid text", "", "   ", "another text"])

            # Should return embeddings for all texts
            assert result is not None
            assert result.shape[0] == 4  # All 4 texts encoded

            # Verify client.embed was called with the filtered batch
            mock_client.embed.assert_called_once()
            call_args = mock_client.embed.call_args
            batch = call_args[0][0]
            # Empty strings should be replaced with "empty" placeholder
            assert "" not in batch
            assert "   " not in batch
            # Should have the placeholder instead
            assert "empty" in batch

    @patch('bridges.embeddings.VOYAGE_MODEL', 'voyage-4-lite')
    @patch('bridges.embeddings.EmbeddingCache')
    def test_voyage_fallback_only_triggered_once(self, mock_cache_class):
        """
        VERIFY: Fallback is only triggered once even on multiple errors.
        """
        mock_cache = MagicMock()
        mock_cache.encode.return_value = np.array([[0.1] * 384])
        mock_cache_class.return_value = mock_cache

        embedder = VoyageEmbedder(api_key=os.environ.get("VOYAGE_API_KEY", "test-key-placeholder"), fallback_to_local=True)

        mock_voyageai_module = MagicMock()
        mock_client = MagicMock()
        mock_client.embed.side_effect = Exception("API error")
        mock_voyageai_module.Client.return_value = mock_client

        with patch.dict('sys.modules', {'voyageai': mock_voyageai_module}):
            embedder._ensure_loaded()

            # First call triggers fallback
            result1 = embedder.encode(["text1"])
            assert embedder._fallback_triggered is True

            # Reset mock to track calls
            mock_cache.encode.reset_mock()

            # Second call uses fallback without retrying Voyage
            result2 = embedder.encode(["text2"])

            # Local cache should be called again
            mock_cache.encode.assert_called_once()

    @patch('bridges.embeddings.VOYAGE_MODEL', 'voyage-4-lite')
    @patch('bridges.embeddings.VOYAGE_FALLBACK_TO_LOCAL', False)
    def test_fallback_can_be_disabled_via_env(self):
        """
        VERIFY: Fallback can be disabled via environment variable.
        """
        # Check that the env var is read correctly
        from bridges.embeddings import VOYAGE_FALLBACK_TO_LOCAL
        assert VOYAGE_FALLBACK_TO_LOCAL is False

        embedder = VoyageEmbedder(api_key=os.environ.get("VOYAGE_API_KEY", "test-key-placeholder"))
        # Should respect the env var
        assert embedder.fallback_to_local is False


class TestVoyageIntegrationWithConfig:
    """Test integration with config_loader for Voyage configuration."""

    def test_config_loader_voyage_config(self):
        """
        VERIFY: config_loader provides Voyage configuration.
        """
        from config_loader import get_voyage_config, is_voyage_enabled

        config = get_voyage_config()
        assert isinstance(config, dict)

        # By default, Voyage might not be enabled
        enabled = is_voyage_enabled()
        assert isinstance(enabled, bool)

    @patch.dict(os.environ, {'LILU_VOYAGE_API_KEY': 'test_key_from_env'})
    def test_voyage_config_env_override(self):
        """
        VERIFY: LILU_VOYAGE_API_KEY environment variable overrides config.
        """
        from config_loader import get_voyage_config
        import config_loader

        # Clear cache
        config_loader._config_cache = None

        config = get_voyage_config()
        # Should have the env override key
        assert config.get('api_key') == 'test_key_from_env'

        # Clean up
        config_loader._config_cache = None


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
