"""LLM provider reachability + model wiring.

Three things must line up for NIMA's enrichment / NER / dream / affect
pipelines to work: a base URL that responds, a model id that exists at that
endpoint, and credentials (when the provider needs them). The checks here
verify each independently so operators see exactly which one is broken.
"""
from __future__ import annotations

import json
import os
import socket
from typing import Optional, Tuple
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from . import check
from .types import CheckResult, Status

_CATEGORY = "llm"

_HTTP_TIMEOUT = 4.0


def _llm_base_url() -> str:
    return (
        os.environ.get("NIMA_LLM_BASE_URL")
        or os.environ.get("NIMA_OLLAMA_BASE_URL")
        or ""
    ).strip()


def _provider() -> str:
    return os.environ.get("NIMA_LLM_PROVIDER", "openai").strip().lower()


def _tcp_check(url: str) -> Optional[str]:
    try:
        parsed = urlparse(url)
    except Exception as exc:  # noqa: BLE001
        return f"unparseable URL: {exc}"
    host = parsed.hostname
    if not host:
        return "URL has no hostname"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=_HTTP_TIMEOUT):
            return None
    except OSError as exc:
        return f"{type(exc).__name__}: {exc}"


def _http_get(url: str, *, timeout: float = _HTTP_TIMEOUT) -> Tuple[Optional[bytes], Optional[str]]:
    try:
        req = Request(url, method="GET")
        with urlopen(req, timeout=timeout) as resp:
            return resp.read(), None
    except URLError as exc:
        return None, f"URLError: {exc.reason}"
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


@check("llm.base_url_set")
def _llm_base_url_set() -> CheckResult:
    base = _llm_base_url()
    if not base:
        return CheckResult(
            name="llm.base_url_set",
            category=_CATEGORY,
            status=Status.ERROR,
            summary="neither NIMA_LLM_BASE_URL nor NIMA_OLLAMA_BASE_URL is set",
            fix_hint="Add NIMA_LLM_BASE_URL=<provider-url> to ~/.nima/.env",
        )
    return CheckResult(
        name="llm.base_url_set",
        category=_CATEGORY,
        status=Status.OK,
        summary=base,
        metadata={"base_url": base, "provider": _provider()},
    )


@check("llm.base_url_reachable")
def _llm_base_url_reachable() -> CheckResult:
    base = _llm_base_url()
    if not base:
        return CheckResult(
            name="llm.base_url_reachable",
            category=_CATEGORY,
            status=Status.SKIP,
            summary="llm.base_url_set must pass first",
        )
    err = _tcp_check(base)
    if err is not None:
        return CheckResult(
            name="llm.base_url_reachable",
            category=_CATEGORY,
            status=Status.ERROR,
            summary=f"cannot reach {base}",
            detail=err,
            fix_hint=(
                "Verify the LLM endpoint is up and that this host has "
                "network access. For Ollama: `ollama serve`. For Tailscale "
                "endpoints: confirm `tailscale status`."
            ),
        )
    return CheckResult(
        name="llm.base_url_reachable",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"TCP open to {base}",
    )


@check("llm.affect_model_set")
def _affect_model_set() -> CheckResult:
    model = os.environ.get("NIMA_AFFECT_MODEL", "").strip()
    if not model:
        return CheckResult(
            name="llm.affect_model_set",
            category=_CATEGORY,
            status=Status.WARN,
            summary="NIMA_AFFECT_MODEL not set — affect tagging will fall back to VADER",
            fix_hint=(
                "Pick a small fast classifier (e.g. an Ollama model) and add "
                "NIMA_AFFECT_MODEL=<id> to ~/.nima/.env"
            ),
        )
    return CheckResult(
        name="llm.affect_model_set",
        category=_CATEGORY,
        status=Status.OK,
        summary=model,
        metadata={"model": model},
    )


@check("llm.embedder_set")
def _embedder_set() -> CheckResult:
    embedder = os.environ.get("NIMA_EMBEDDER", "").strip().lower()
    if not embedder:
        return CheckResult(
            name="llm.embedder_set",
            category=_CATEGORY,
            status=Status.WARN,
            summary="NIMA_EMBEDDER not set — defaults will be used",
            fix_hint=(
                "Set NIMA_EMBEDDER to one of: ollama, voyage. The default behavior "
                "is provider-dependent and surprises operators."
            ),
        )
    return CheckResult(
        name="llm.embedder_set",
        category=_CATEGORY,
        status=Status.OK,
        summary=embedder,
        metadata={"embedder": embedder},
    )


@check("llm.ollama_model_present")
def _ollama_model_present() -> CheckResult:
    """For Ollama backends: the configured model is in the provider's catalog.

    Skipped for non-Ollama providers (no equivalent listing API at OpenAI-style
    endpoints that's worth probing here — model presence shows up the first
    time we call /chat/completions, which the live system already handles).
    """
    base = _llm_base_url()
    if not base:
        return CheckResult(
            name="llm.ollama_model_present",
            category=_CATEGORY,
            status=Status.SKIP,
            summary="no base URL configured",
        )
    # Ollama exposes /api/tags listing local models. Other providers don't,
    # so we sniff: if the host responds to /api/tags we treat it as Ollama.
    base_clean = base.rstrip("/").removesuffix("/v1")
    body, err = _http_get(f"{base_clean}/api/tags")
    if err is not None:
        # Not an Ollama-style endpoint — skip rather than error.
        return CheckResult(
            name="llm.ollama_model_present",
            category=_CATEGORY,
            status=Status.SKIP,
            summary=f"endpoint at {base_clean} doesn't appear to be Ollama (skipping)",
        )
    try:
        data = json.loads(body or b"{}")
    except json.JSONDecodeError:
        return CheckResult(
            name="llm.ollama_model_present",
            category=_CATEGORY,
            status=Status.WARN,
            summary="Ollama /api/tags returned non-JSON",
        )
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return CheckResult(
            name="llm.ollama_model_present",
            category=_CATEGORY,
            status=Status.WARN,
            summary="Ollama /api/tags response missing 'models' list",
        )
    # Ollama tag-matching: a configured value of "nomic-embed-text" should
    # match an installed "nomic-embed-text:latest". The Ollama daemon treats
    # ":latest" as the default tag, but only one of the two strings is in
    # the /api/tags response. We normalize both sides to the colon-prefixed
    # form so the comparison is symmetric.
    def _with_tag(name: str) -> str:
        return name if ":" in name else f"{name}:latest"

    available = {
        _with_tag(m.get("name", ""))
        for m in models
        if isinstance(m, dict) and m.get("name")
    }
    wanted = {
        os.environ.get(env_var, "").strip()
        for env_var in (
            "NIMA_LLM_MODEL",
            "NIMA_DISTILL_MODEL",
            "NIMA_AFFECT_MODEL",
            "NIMA_OLLAMA_MODEL",
        )
    }
    wanted.discard("")
    wanted_normalized = {_with_tag(m) for m in wanted}
    missing = sorted(m for m in wanted_normalized if m not in available)
    if missing:
        return CheckResult(
            name="llm.ollama_model_present",
            category=_CATEGORY,
            status=Status.WARN,
            summary=f"{len(missing)} configured model(s) not in Ollama catalog",
            detail=(
                "Configured but not pulled: " + ", ".join(missing) + "\n"
                "Available: " + ", ".join(sorted(available)[:8])
                + (" …" if len(available) > 8 else "")
            ),
            fix_hint=(
                "Either `ollama pull <model>` for each missing model, or "
                "switch the env var to a model that's already available."
            ),
            metadata={
                "missing": missing,
                "available_count": len(available),
            },
        )
    return CheckResult(
        name="llm.ollama_model_present",
        category=_CATEGORY,
        status=Status.OK,
        summary=f"all {len(wanted)} configured model(s) available in Ollama catalog",
        metadata={
            "wanted": sorted(wanted),
            "available_count": len(available),
        },
    )
