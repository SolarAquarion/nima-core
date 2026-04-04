"""NIMA Federation — Independent and Federated Memory Model.

This module implements the federation layer for querying across multiple
NIMA gateway memories. It is completely optional — local memory works without it.

Architecture:
    - Local memory first (each gateway owns its nima.db)
    - Federation layer for cross-gateway queries (optional)
    - Gateway registry for endpoint management
    - Pluggable — no federation required for standalone operation

Usage:
    from nima_core.federation import FederationClient, GatewayRegistry

    # Local-only (no registry needed)
    client = FederationClient()
    results = client.query_local("David's project")

    # With federation (requires registry.json)
    results = client.query_federated("AtlasDB bug fix")

    # Hybrid: local first, federated if needed
    results = client.query_hybrid("NIMA architecture", local_results=3)

See docs/INDEPENDENT_AND_FEDERATED_MEMORY_MODEL.md for full specification.
"""

from .client import FederationClient, FederatedMemoryResult
from .registry import Gateway, GatewayRegistry, get_gateway_id_from_env

__all__ = [
    "FederationClient",
    "FederatedMemoryResult",
    "Gateway",
    "GatewayRegistry",
    "get_gateway_id_from_env",
]
