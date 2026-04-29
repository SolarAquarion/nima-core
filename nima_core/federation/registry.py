"""NIMA Gateway Registry — Federated memory gateway management.

This module manages the registry of gateway memory endpoints for federation.
It is completely optional — local memory works without it.

Example registry.json (substitute your own gateway id, display name, and URL —
do not copy the placeholder values verbatim):
{
  "gateways": [
    {
      "gateway_id": "<gateway-id>",
      "label": "<Display Name>",
      "memory_url": "<NIMA_API_URL, e.g. http://127.0.0.1:8766>",
      "enabled": true,
      "priority": 100,
      "tags": ["primary", "local"]
    }
  ]
}
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from nima_core.config import NIMA_HOME

logger = logging.getLogger(__name__)

DEFAULT_REGISTRY_PATH = NIMA_HOME / "config" / "gateway_registry.json"


@dataclass(frozen=True)
class Gateway:
    """Represents a gateway in the federation."""

    gateway_id: str
    label: str
    memory_url: str
    enabled: bool = True
    priority: int = 100
    tags: List[str] = field(default_factory=list)
    timeout_ms: int = 5000
    auth_mode: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "gateway_id": self.gateway_id,
            "label": self.label,
            "memory_url": self.memory_url,
            "enabled": self.enabled,
            "priority": self.priority,
            "tags": self.tags,
            "timeout_ms": self.timeout_ms,
            "auth_mode": self.auth_mode,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Gateway":
        return cls(
            gateway_id=data["gateway_id"],
            label=data.get("label", data["gateway_id"]),
            memory_url=data["memory_url"],
            enabled=data.get("enabled", True),
            priority=data.get("priority", 100),
            tags=data.get("tags", []),
            timeout_ms=data.get("timeout_ms", 5000),
            auth_mode=data.get("auth_mode"),
        )


class GatewayRegistry:
    """Manages the registry of gateway memory endpoints.

    This is a lightweight registry that can be loaded from a JSON file.
    If no registry exists, local-only mode is assumed.

    Usage:
        registry = GatewayRegistry()
        local_gateway = registry.get_local_gateway()
        all_enabled = registry.get_enabled_gateways()
    """

    def __init__(self, registry_path: Optional[Path] = None) -> None:
        self._path = Path(registry_path) if registry_path else DEFAULT_REGISTRY_PATH
        self._gateways: Dict[str, Gateway] = {}
        self._load()

    def _load(self) -> None:
        """Load registry from JSON file."""
        if not self._path.exists():
            logger.debug(
                "No gateway registry found at %s — local-only mode", self._path
            )
            return

        try:
            data = json.loads(self._path.read_text())
            for gw_data in data.get("gateways", []):
                try:
                    gw = Gateway.from_dict(gw_data)
                    self._gateways[gw.gateway_id] = gw
                except Exception as e:
                    logger.warning("Failed to parse gateway entry: %s", e)
            logger.info("Loaded %d gateways from registry", len(self._gateways))
        except Exception as e:
            logger.error("Failed to load gateway registry: %s", e)

    def save(self) -> None:
        """Save registry to JSON file."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "gateways": [gw.to_dict() for gw in self._gateways.values()],
            "updated_at": int(os.time()),
        }
        self._path.write_text(json.dumps(data, indent=2))

    def get_gateway(self, gateway_id: str) -> Optional[Gateway]:
        """Get a gateway by ID."""
        return self._gateways.get(gateway_id)

    def get_enabled_gateways(self) -> List[Gateway]:
        """Get all enabled gateways sorted by priority (highest first)."""
        return sorted(
            [gw for gw in self._gateways.values() if gw.enabled],
            key=lambda g: (-g.priority, g.gateway_id),
        )

    def get_local_gateway(self) -> Optional[Gateway]:
        """Get the local gateway (tagged 'local' or highest priority)."""
        # First try to find explicitly tagged 'local' gateway
        for gw in self._gateways.values():
            if gw.enabled and "local" in gw.tags:
                return gw
        # Fall back to highest priority
        enabled = self.get_enabled_gateways()
        return enabled[0] if enabled else None

    def add_gateway(self, gateway: Gateway) -> None:
        """Add or update a gateway."""
        self._gateways[gateway.gateway_id] = gateway

    def remove_gateway(self, gateway_id: str) -> bool:
        """Remove a gateway. Returns True if removed."""
        if gateway_id in self._gateways:
            del self._gateways[gateway_id]
            return True
        return False

    def is_federated(self) -> bool:
        """Return True if federation is configured (more than one gateway)."""
        return len(self.get_enabled_gateways()) > 1

    def __len__(self) -> int:
        return len(self._gateways)


def get_gateway_id_from_env() -> str:
    """Get the current gateway ID from environment or hostname."""
    import socket

    return os.environ.get("NIMA_GATEWAY_ID") or socket.gethostname().split(".")[0]
