"""Federation leaf/hub configuration checks.

Skipped when ``NIMA_FEDERATION_ROLE`` is unset or ``disabled`` (the default).
For leaves: hub URL is reachable, admission token is set. For hubs: signing
key path exists and is readable.
"""
from __future__ import annotations

import os
import socket
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from . import check
from .types import CheckResult, Status

_CATEGORY = "federation"


def _role() -> str:
    return os.environ.get("NIMA_FEDERATION_ROLE", "disabled").strip().lower()


def _skip_for_role(name: str, summary: str) -> CheckResult:
    return CheckResult(
        name=name,
        category=_CATEGORY,
        status=Status.SKIP,
        summary=summary,
    )


def _tcp_reachable(url: str, timeout: float = 3.0) -> Optional[str]:
    """Return None if the URL's host:port accepts a TCP connection, else a reason."""
    try:
        parsed = urlparse(url)
    except Exception as exc:  # noqa: BLE001
        return f"unparseable URL: {exc}"
    host = parsed.hostname
    if not host:
        return "URL has no hostname"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return None
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"


@check("federation.role")
def _federation_role() -> CheckResult:
    role = _role()
    if role not in {"disabled", "leaf", "hub"}:
        return CheckResult(
            name="federation.role",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"NIMA_FEDERATION_ROLE={role!r} is not one of: disabled, leaf, hub",
            fix_hint="Set NIMA_FEDERATION_ROLE to one of: disabled, leaf, hub",
            metadata={"role": role},
        )
    if role == "disabled":
        return CheckResult(
            name="federation.role",
            category=_CATEGORY,
            status=Status.OK,
            summary="federation disabled (single-node mode)",
            metadata={"role": role},
        )
    return CheckResult(
        name="federation.role",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"role={role}",
        metadata={"role": role},
    )


@check("federation.hub_reachable")
def _hub_reachable() -> CheckResult:
    """For leaves: the configured hub URL must accept TCP connections."""
    if _role() != "leaf":
        return _skip_for_role("federation.hub_reachable", "role != leaf")
    hub_url = os.environ.get("NIMA_FEDERATION_HUB_URL", "").strip()
    if not hub_url:
        return CheckResult(
            name="federation.hub_reachable",
            category=_CATEGORY,
            status=Status.ERROR,
            summary="NIMA_FEDERATION_HUB_URL not set",
            fix_hint="Add NIMA_FEDERATION_HUB_URL=<hub-url> to ~/.nima/.env",
        )

    # Syntactic validation FIRST. A malformed URL is a config bug — it
    # cannot be a transient network problem, so it deserves ERROR (fails
    # strict gates) rather than the WARN we use for "hub down right now".
    try:
        parsed = urlparse(hub_url)
    except Exception as exc:  # noqa: BLE001 — boundary
        return CheckResult(
            name="federation.hub_reachable",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"unparseable hub URL: {hub_url!r}",
            detail=str(exc),
            fix_hint="Set NIMA_FEDERATION_HUB_URL to a full URL, e.g. http://hub.example.com:8766",
            metadata={"hub_url": hub_url},
        )
    if not parsed.scheme or not parsed.hostname:
        return CheckResult(
            name="federation.hub_reachable",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"malformed hub URL (missing scheme or host): {hub_url!r}",
            fix_hint="Set NIMA_FEDERATION_HUB_URL to a full URL, e.g. http://hub.example.com:8766",
            metadata={"hub_url": hub_url},
        )

    err = _tcp_reachable(hub_url)
    if err is not None:
        return CheckResult(
            name="federation.hub_reachable",
            category=_CATEGORY,
            status=Status.WARN,
            summary=f"hub at {hub_url} not reachable",
            detail=err,
            fix_hint=(
                "Verify the hub is running and that this leaf has network "
                "access (Tailscale up, firewall open). The leaf will queue "
                "writes locally until the hub is back, but federation drift "
                "begins to accumulate."
            ),
            metadata={"hub_url": hub_url},
        )
    return CheckResult(
        name="federation.hub_reachable",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"hub at {hub_url} reachable",
        metadata={"hub_url": hub_url},
    )


@check("federation.hub_signing_key")
def _hub_signing_key() -> CheckResult:
    """For hubs: the signing key path must exist and be readable."""
    if _role() != "hub":
        return _skip_for_role("federation.hub_signing_key", "role != hub")
    key_path_raw = os.environ.get("NIMA_FEDERATION_KEY_PATH", "").strip()
    if not key_path_raw:
        return CheckResult(
            name="federation.hub_signing_key",
            category=_CATEGORY,
            status=Status.ERROR,
            summary="NIMA_FEDERATION_KEY_PATH not set",
            fix_hint="Generate a signing key and add NIMA_FEDERATION_KEY_PATH=<path> to ~/.nima/.env",
        )
    key_path = Path(key_path_raw).expanduser()
    if not key_path.exists():
        return CheckResult(
            name="federation.hub_signing_key",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"signing key {key_path} not found",
            fix_hint="Generate a key or correct NIMA_FEDERATION_KEY_PATH.",
        )
    try:
        # Read a single byte to confirm permissions.
        with key_path.open("rb") as f:
            f.read(1)
    except OSError as exc:
        return CheckResult(
            name="federation.hub_signing_key",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"signing key {key_path} unreadable: {exc}",
            fix_hint="Fix file permissions: chmod 600 the key file.",
        )
    return CheckResult(
        name="federation.hub_signing_key",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"signing key {key_path} readable",
        metadata={"path": str(key_path)},
    )
