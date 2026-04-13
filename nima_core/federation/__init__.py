"""NIMA Federation primitives (PR4).

Exports both the legacy gateway client/registry API and the new PR4
hub-and-spoke protocol primitives. hub_endpoints is NOT imported here
to avoid pulling FastAPI types on leaf nodes that don't need it.
"""

from .client import FederationClient, FederatedMemoryResult
from .registry import Gateway, GatewayRegistry, get_gateway_id_from_env
from nima_core.federation.jwt import (
    RevocationList,
    decode_jwt_unverified,
    load_or_create_ed25519_keypair,
    sign_jwt,
    verify_jwt,
)
from nima_core.federation.resolver import resolve_read_namespaces_with_cache
from nima_core.federation.sync_daemon import _sync_daemon_loop

__all__ = [
    # Legacy gateway API
    "FederationClient",
    "FederatedMemoryResult",
    "Gateway",
    "GatewayRegistry",
    "get_gateway_id_from_env",
    # PR4 protocol primitives
    "RevocationList",
    "decode_jwt_unverified",
    "load_or_create_ed25519_keypair",
    "resolve_read_namespaces_with_cache",
    "sign_jwt",
    "verify_jwt",
    "_sync_daemon_loop",
]
