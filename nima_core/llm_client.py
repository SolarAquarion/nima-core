"""
NIMA Unified LLM Client
========================
Single source of truth for all LLM calls across nima-core.

Provider chain (first available wins):
  1. NIMA_LLM_BASE + NIMA_LLM_KEY (OpenAI-compatible: Ollama Cloud, vLLM, etc.)
  2. ANTHROPIC_API_KEY + ANTHROPIC_BASE_URL (Anthropic / Z.AI proxy)
  3. OPENAI_API_KEY (OpenAI direct)

Environment Variables:
  NIMA_LLM_BASE       OpenAI-compatible base URL (e.g. https://ollama.com/v1)
  NIMA_LLM_KEY        API key for the above
  NIMA_LLM_MODEL      Default model (default: qwen3.5:cloud)
  NIMA_DISTILL_MODEL   Model for distillation/cheap tasks (default: same as LLM_MODEL)
  ANTHROPIC_API_KEY    Anthropic API key
  ANTHROPIC_BASE_URL   Anthropic base URL (default: https://api.anthropic.com)
  OPENAI_API_KEY       OpenAI API key
  OPENAI_BASE_URL      OpenAI base URL (default: https://api.openai.com/v1)

Usage:
    from nima_core.llm_client import llm_complete, get_llm_config, load_nima_env

    # Auto-loads ~/.nima/.env on import
    response = llm_complete("Summarize this conversation", max_tokens=200)
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
import urllib.error
from pathlib import Path
from typing import Optional, Dict, Any

__all__ = [
    "llm_complete",
    "get_llm_config",
    "load_nima_env",
]

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────
APPLICATION_JSON = "application/json"

# ── Auto-load .env on import ─────────────────────────────────────────────────

def _parse_env_line(line: str):
    """Parse a single .env line; return (key, value) or None if invalid/comment."""
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        return None
    key, val = line.split("=", 1)
    val = val.strip()
    # Strip surrounding quotes if present
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1]
    return key, val


def load_nima_env():
    """Load ~/.nima/.env into os.environ (force override)."""
    env_path = Path.home() / ".nima" / ".env"
    if env_path.exists():
        with open(env_path) as f:
            for raw in f:
                parsed = _parse_env_line(raw)
                if parsed:
                    os.environ[parsed[0]] = parsed[1]  # Force override

load_nima_env()

# ── Provider Detection ────────────────────────────────────────────────────────

def _openai_compatible_config(base_url: str, key: str, model: str) -> Dict[str, Any]:
    """Build config dict for an OpenAI-compatible endpoint."""
    base = base_url.rstrip("/")
    return {
        "provider": "openai-compatible",
        "base_url": base,
        "model": model,
        "key": key,
        "headers": {
            "Authorization": f"Bearer {key}",
            "Content-Type": APPLICATION_JSON,
        },
        "endpoint": f"{base}/chat/completions",
        "response_path": ["choices", 0, "message", "content"],
    }


def _anthropic_config(key: str, base_url: str, model: str) -> Dict[str, Any]:
    """Build config dict for an Anthropic endpoint."""
    base = base_url.rstrip("/")
    endpoint = (base + "/messages") if "/v1" in base else (base + "/v1/messages")
    return {
        "provider": "anthropic",
        "base_url": base_url,
        "model": model,
        "key": key,
        "headers": {
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "content-type": APPLICATION_JSON,
        },
        "endpoint": endpoint,
        "response_path": ["content", 0, "text"],
    }


def _openai_config(key: str, base_url: str, model: str) -> Dict[str, Any]:
    """Build config dict for the OpenAI direct endpoint."""
    base = base_url.rstrip("/")
    return {
        "provider": "openai",
        "base_url": base_url,
        "model": model,
        "key": key,
        "headers": {
            "Authorization": f"Bearer {key}",
            "Content-Type": APPLICATION_JSON,
        },
        "endpoint": f"{base}/chat/completions",
        "response_path": ["choices", 0, "message", "content"],
    }


def get_llm_config(model_override: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    Detect the best available LLM provider.
    Returns dict with: provider, base_url, model, key, headers
    """
    llm_base = os.environ.get("NIMA_LLM_BASE", "")
    llm_key = os.environ.get("NIMA_LLM_KEY", "")
    llm_model = model_override or os.environ.get("NIMA_LLM_MODEL", "qwen3.5:cloud")

    # 1. OpenAI-compatible (Ollama Cloud, vLLM, LiteLLM, etc.)
    if llm_base and llm_key:
        return _openai_compatible_config(llm_base, llm_key, llm_model)

    # 2. Anthropic (direct or proxy like Z.AI)
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if anthropic_key:
        anthropic_base = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
        anthropic_model = model_override or os.environ.get("NIMA_DISTILL_MODEL", "claude-haiku-4-5")
        return _anthropic_config(anthropic_key, anthropic_base, anthropic_model)

    # 3. OpenAI direct
    openai_key = os.environ.get("OPENAI_API_KEY", "")
    if openai_key:
        openai_base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
        openai_model = model_override or os.environ.get("NIMA_LLM_MODEL", "gpt-4o-mini")
        return _openai_config(openai_key, openai_base, openai_model)

    return None


# ── Unified Completion ────────────────────────────────────────────────────────

def llm_complete(
    prompt: str,
    model: Optional[str] = None,
    max_tokens: int = 200,
    timeout: int = 30,
    system: Optional[str] = None,
) -> Optional[str]:
    """
    Send a completion request to the best available LLM provider.
    
    Args:
        prompt: User message / prompt text
        model: Override model name (otherwise uses env config)
        max_tokens: Max response tokens
        timeout: HTTP timeout in seconds
        system: Optional system message
    
    Returns:
        Response text, or None if all providers fail
    """
    config = get_llm_config(model_override=model)
    if not config:
        logger.warning("No LLM provider configured (set NIMA_LLM_BASE+KEY, ANTHROPIC_API_KEY, or OPENAI_API_KEY)")
        return None

    try:
        # Build messages
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        # Build payload (Anthropic uses different format)
        if config["provider"] == "anthropic":
            payload = {
                "model": config["model"],
                "max_tokens": max_tokens,
                "messages": messages,
            }
            if system:
                payload["system"] = system
                payload["messages"] = [m for m in messages if m["role"] != "system"]
        else:
            payload = {
                "model": config["model"],
                "max_tokens": max_tokens,
                "messages": messages,
            }

        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            config["endpoint"],
            data=data,
            headers=config["headers"],
        )

        with urllib.request.urlopen(req, timeout=timeout) as resp:
            result = json.loads(resp.read())
            # Navigate response path
            value = result
            for key in config["response_path"]:
                value = value[key]
            text = value.strip() if isinstance(value, str) else str(value)
            return text if text and len(text) > 5 else None

    except urllib.error.HTTPError as e:
        logger.warning(
            "LLM HTTP %d from %s (%s) — %s",
            e.code, config["provider"], config["endpoint"],
            e.read().decode()[:200] if hasattr(e, 'read') else str(e)
        )
        return None
    except Exception as e:
        logger.warning("LLM error from %s: %s", config["provider"], e)
        return None


def llm_complete_with_fallback(
    prompt: str,
    model: Optional[str] = None,
    max_tokens: int = 200,
    timeout: int = 30,
    system: Optional[str] = None,
) -> Optional[str]:
    """
    Try all providers in order until one succeeds.
    Unlike llm_complete (which picks the best), this tries ALL of them.
    """
    # Try with auto-detected provider first
    result = llm_complete(prompt, model=model, max_tokens=max_tokens, timeout=timeout, system=system)
    if result:
        return result

    # Try remaining providers explicitly
    providers = [
        ("nima", "NIMA_LLM_BASE", "NIMA_LLM_KEY"),
        ("anthropic", "ANTHROPIC_API_KEY", None),
        ("openai", "OPENAI_API_KEY", None),
    ]
    
    for provider_name, key1, key2 in providers:
        # Skip if this provider was already tried (has keys)
        if key1 and os.environ.get(key1):
            continue
        if key2 and os.environ.get(key2):
            continue
        
        # Try this provider
        result = llm_complete(prompt, model=provider_name, max_tokens=max_tokens, timeout=timeout, system=system)
        if result:
            return result

    return None


# ── Extractive Fallback (no LLM needed) ──────────────────────────────────────

def extractive_distill(texts: list, date_str: str = "", max_len: int = 300) -> str:
    """
    Simple extractive summary when no LLM is available.
    Takes first meaningful sentence from each text.
    """
    sentences = []
    for text in texts[:10]:
        # Get first sentence
        for sent in text.replace("\n", ". ").split(". "):
            sent = sent.strip()
            if len(sent) > 20 and not sent.startswith("[") and not sent.startswith("{"):
                sentences.append(sent)
                break

    if not sentences:
        return f"Session from {date_str} ({len(texts)} turns)"

    combined = ". ".join(sentences[:5])
    if len(combined) > max_len:
        combined = combined[:max_len] + "..."
    
    prefix = f"Session {date_str}: " if date_str else ""
    return prefix + combined
