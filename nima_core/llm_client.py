"""
NIMA Unified LLM Client
========================
Single source of truth for LLM calls across nima-core.

Canonical environment variables:
  NIMA_LLM_PROVIDER
  NIMA_LLM_API_KEY
  NIMA_LLM_MODEL
  NIMA_LLM_BASE_URL

Backward compatibility:
  - provider=openai   falls back to OPENAI_API_KEY when NIMA_LLM_API_KEY is unset
  - provider=anthropic falls back to ANTHROPIC_API_KEY when NIMA_LLM_API_KEY is unset
  - provider can be inferred from NIMA_LLM_BASE_URL; otherwise defaults to openai
"""

from __future__ import annotations

import json
import logging
import socket
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
from typing import Optional, Dict, Any

from nima_core.llm_config import resolve_llm_config

__all__ = ["llm_complete", "get_llm_config", "load_nima_env"]
logger = logging.getLogger(__name__)
APPLICATION_JSON = "application/json"


def _strip_thinking(text: str) -> str:
    """Strip <think> blocks from LLM responses (MiniMax M2.7).

    Recover content after </|eot_id|> or </|assistant|> or </|think|> or </|complete|> or </think>"""
    import re
    # Remove <think> blocks
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL | re.IGNORECASE)
    # Also handle other common thinking tag endings
    text = re.sub(r'<|begin_of_thought\|>.*?<|end_of_thought\|>', '', text, flags=re.DOTALL | re.IGNORECASE)
    # If nothing left after stripping, return empty (caller will handle)
    return text.strip()


def load_nima_env():
    """Load ~/.nima/.env — delegates to config._load_nima_dotenv (single implementation)."""
    from nima_core.config import _load_nima_dotenv
    _load_nima_dotenv()


load_nima_env()


def _openai_config(key: str, base_url: str, model: str) -> Dict[str, Any]:
    base = base_url.rstrip("/")
    headers = {"Content-Type": APPLICATION_JSON}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return {
        "provider": "openai",
        "base_url": base,
        "model": model,
        "key": key,
        "headers": headers,
        "endpoint": f"{base}/chat/completions",
        "response_path": ["choices", 0, "message", "content"],
    }


def _find_text_block(content: list) -> str:
    """Extract text from Anthropic content array, skipping thinking blocks."""
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            return block.get("text", "")
    # Fallback: first block's text key
    if content and isinstance(content[0], dict):
        return content[0].get("text", "")
    return ""


def _anthropic_config(key: str, base_url: str, model: str) -> Dict[str, Any]:
    base = base_url.rstrip("/")
    endpoint = (base + "/messages") if base.endswith("/v1") else (base + "/v1/messages")
    headers = {"anthropic-version": "2023-06-01", "content-type": APPLICATION_JSON}
    if key:
        headers["x-api-key"] = key
    return {
        "provider": "anthropic",
        "base_url": base,
        "model": model,
        "key": key,
        "headers": headers,
        "endpoint": endpoint,
        "response_path": ["content"],
    }


def get_llm_config(
    model_override: Optional[str] = None,
    provider_override: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    resolved = resolve_llm_config(
        provider=provider_override,
        model=model_override,
        api_key=api_key,
    )
    base_url = (resolved.base_url or "").lower()
    is_local = resolved.provider in ("ollama", "vllm") or any(
        h in base_url for h in ("localhost", "127.0.0.1", "ollama")
    )
    if not resolved.api_key and not is_local:
        return None
    if resolved.provider == "anthropic":
        return _anthropic_config(resolved.api_key, resolved.base_url, resolved.model)
    return _openai_config(resolved.api_key, resolved.base_url, resolved.model)


def _do_llm_request(prompt: str, config: Dict[str, Any], max_tokens: int = 4096, timeout: int = 120, system: Optional[str] = None) -> Optional[str]:
    endpoint = config.get("endpoint")
    if not endpoint:
        return None
    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https"):
        logger.warning("Invalid URL scheme in endpoint: %s", endpoint)
        return None

    if config["provider"] == "anthropic":
        payload = {
            "model": config["model"],
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if system:
            payload["system"] = system
    else:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        payload = {
            "model": config["model"],
            "messages": messages,
            "max_tokens": max_tokens,
        }

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers=dict(config["headers"]),
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    out = data
    for key in config["response_path"]:
        if isinstance(out, list):
            # If the key itself is an int (like 0), consume it as an index
            if isinstance(key, int):
                out = out[key]
                continue
            out = out[0]
        out = out[key]
    # Handle Anthropic content arrays (may contain thinking blocks)
    if isinstance(out, list):
        out = _find_text_block(out)
    # Disabled reasoning-model fallback: do NOT use provider "reasoning" fields as content.
    return out.strip() if isinstance(out, str) else out


def llm_complete(
    prompt: str,
    model: Optional[str] = None,
    max_tokens: int = 4096,
    timeout: int = 120,
    system: Optional[str] = None,
    provider_override: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Optional[str]:
    config = get_llm_config(
        model_override=model,
        provider_override=provider_override,
        api_key=api_key,
    )
    if not config:
        logger.warning("No LLM provider configured (set NIMA_LLM_PROVIDER, NIMA_LLM_API_KEY, NIMA_LLM_MODEL, and optionally NIMA_LLM_BASE_URL)")
        return None

    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    if config["provider"] == "anthropic":
        payload = {"model": config["model"], "max_tokens": max_tokens, "messages": [m for m in messages if m["role"] != "system"]}
        if system:
            payload["system"] = system
    else:
        payload = {"model": config["model"], "max_tokens": max_tokens, "messages": messages}

    endpoint = config.get("endpoint", "")
    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https"):
        logger.warning("Invalid URL scheme in endpoint: %s", endpoint)
        return None

    data = json.dumps(payload).encode("utf-8")
    retries = 3
    backoff = 0.75

    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(config["endpoint"], data=data, headers=config["headers"])
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                result = json.loads(resp.read())
                value = result
                for key in config["response_path"]:
                    if isinstance(value, list):
                        if isinstance(key, int):
                            value = value[key]
                            continue
                        value = value[0]
                    value = value[key]
                if isinstance(value, list):
                    value = _find_text_block(value)
                if not isinstance(value, str):
                    return None
                text = _strip_thinking(value.strip())
                return text if text else None
        except urllib.error.HTTPError as e:
            if hasattr(e, "read"):
                raw = e.read()
                if isinstance(raw, bytes):
                    body = raw.decode("utf-8", errors="replace")[:200]
                else:
                    body = str(raw)[:200]
            else:
                body = repr(e)
            retryable = e.code in {408, 429, 500, 502, 503, 504}
            if retryable and attempt < retries:
                logger.warning(
                    "LLM HTTP %d from %s (%s) [attempt %d/%d] — retrying",
                    e.code,
                    config["provider"],
                    config["endpoint"],
                    attempt,
                    retries,
                )
                time.sleep(backoff * attempt)
                continue
            logger.warning("LLM HTTP %d from %s (%s) — %s", e.code, config["provider"], config["endpoint"], body)
            return None
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as e:
            if attempt < retries:
                logger.warning("LLM error from %s [attempt %d/%d]: %s — retrying", config["provider"], attempt, retries, e)
                time.sleep(backoff * attempt)
                continue
            logger.warning("LLM error from %s: %s", config["provider"], e)
            return None
        except (json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError) as e:
            logger.warning("LLM response parse error from %s: %s", config["provider"], e)
            return None
        except Exception as e:
            logger.warning("LLM non-retryable error from %s: %s", config["provider"], e)
            return None
    return None


def llm_complete_with_fallback(prompt: str, model: Optional[str] = None, max_tokens: int = 4096, timeout: int = 120, system: Optional[str] = None) -> Optional[str]:
    """Try auto-detected provider first, then explicit providers without duplicating request logic."""
    tried = set()
    for provider in (None, "openai", "anthropic"):
        try:
            cfg = get_llm_config(model_override=model, provider_override=provider)
            provider_name = cfg.get("provider") if cfg else None
            if provider_name in tried:
                continue
            if provider_name:
                tried.add(provider_name)
            result = llm_complete(
                prompt,
                model=model,
                max_tokens=max_tokens,
                timeout=timeout,
                system=system,
                provider_override=provider,
            )
            if result is not None:
                return result
        except Exception as e:
            logger.warning(f"LLM fallback attempt failed ({provider or 'auto'}): {e}")
            continue
    return None

def extractive_distill(texts: list, date_str: str = "", max_len: int = 300) -> str:
    sentences = []
    for text in texts[:10]:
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
