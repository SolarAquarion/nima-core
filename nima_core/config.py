"""
nima_core.config
~~~~~~~~~~~~~~~~
Single source of truth for all environment variables.

Replaces scattered os.environ.get() calls across the codebase.
All modules should import from here instead of reading env vars directly.

Canonical env vars only (legacy aliases removed).
"""

import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


# ── Load ~/.nima/.env BEFORE reading any env vars ─────────────────────────────
def _load_nima_dotenv() -> None:
    """Parse ~/.nima/.env and inject into os.environ (no-op if missing/unreadable)."""
    env_path = Path.home() / ".nima" / ".env"
    if not env_path.exists():
        return
    try:
        with env_path.open() as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                val = val.strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                    val = val[1:-1]
                # Only set if not already in the environment — explicit env vars
                # (e.g. from test fixtures or deployment overrides) take precedence.
                os.environ.setdefault(key, val)
    except OSError as exc:
        logger.debug("Failed to read %s: %s", env_path, exc)


_load_nima_dotenv()


def _warn_legacy_env_vars_once() -> None:
    """Warn once when removed legacy env vars are present without canonical replacements."""
    legacy_to_canonical = {
        "NIMA_DB": "NIMA_DB_PATH",
        "NIMA_SQLITE_DB": "NIMA_DB_PATH",
        "LILU_WORKSPACE": "OPENCLAW_WORKSPACE",
        "NIMA_LLM_BASE": "NIMA_LLM_BASE_URL",
        "NIMA_LLM_KEY": "NIMA_LLM_API_KEY",
    }
    for legacy, canonical in legacy_to_canonical.items():
        if os.environ.get(legacy) and not os.environ.get(canonical):
            logger.warning(
                "Legacy env var %s is ignored; set %s instead.",
                legacy,
                canonical,
            )


_warn_legacy_env_vars_once()


# ── Safe env-var helpers ──────────────────────────────────────────────────────


def _get_env_int(key: str, default: int) -> int:
    """Return *key* from the environment as ``int``, falling back to *default* on missing/invalid values."""
    try:
        return int(os.environ.get(key, default))
    except (ValueError, TypeError):
        return default


def _get_env_float(key: str, default: float) -> float:
    """Return *key* from the environment as ``float``, falling back to *default* on missing/invalid values."""
    try:
        return float(os.environ.get(key, default))
    except (ValueError, TypeError):
        return default


def _get_env_bool(key: str, default: bool = False) -> bool:
    """Return *key* from the environment as ``bool``.

    Accepts ``1 / true / yes / on`` (case-insensitive) as *True* and anything
    else as *False*, mirroring the semantics used throughout NIMA feature flags.
    Falls back to *default* when the variable is unset.
    """
    raw_default = "1" if default else "0"
    return os.environ.get(key, raw_default).strip().lower() in {"1", "true", "yes", "on"}


# ── Core paths ────────────────────────────────────────────────────────────────


def get_db_path() -> str:
    """Return NIMA_DB_PATH as a string — use instead of hardcoded Path.home()/.nima paths."""
    return str(NIMA_DB_PATH)


NIMA_HOME: Path = Path(os.path.expanduser(os.environ.get("NIMA_HOME", "~/.nima")))

# Canonical DB path
NIMA_DB_PATH: Path = Path(
    os.path.expanduser(
        os.environ.get("NIMA_DB_PATH", str(NIMA_HOME / "memory" / "nima.db"))
    )
)

NIMA_MEMORY_DIR: Path = Path(
    os.path.expanduser(os.environ.get("NIMA_MEMORY_DIR", str(NIMA_HOME / "memory")))
)

NIMA_DATA_DIR: Path = Path(
    os.path.expanduser(os.environ.get("NIMA_DATA_DIR", str(NIMA_HOME / "memory")))
)

NIMA_DREAMS_DIR: Path = Path(
    os.path.expanduser(os.environ.get("NIMA_DREAMS_DIR", str(NIMA_HOME / "dreams")))
)

# ── OpenClaw paths ────────────────────────────────────────────────────────────
# Canonical workspace path
OPENCLAW_WORKSPACE: Path = Path(
    os.path.expanduser(os.environ.get("OPENCLAW_WORKSPACE", "~/.openclaw/workspace"))
)

OPENCLAW_CONFIG: Path = Path(
    os.path.expanduser(os.environ.get("OPENCLAW_CONFIG", "~/.openclaw/openclaw.json"))
)

# ── LLM config ────────────────────────────────────────────────────────────────
# Sourced from ~/.nima/.env (loaded by _load_nima_dotenv() above)
# No hardcoded defaults — if ~/.nima/.env doesn't set it, it will be empty string
NIMA_LLM_PROVIDER: str = os.environ.get("NIMA_LLM_PROVIDER", "")
NIMA_LLM_API_KEY: str = os.environ.get("NIMA_LLM_API_KEY", "")
NIMA_LLM_BASE_URL: str = os.environ.get("NIMA_LLM_BASE_URL", "")
NIMA_LLM_MODEL: str = os.environ.get("NIMA_LLM_MODEL", "")
NIMA_DISTILL_MODEL: str = os.environ.get("NIMA_DISTILL_MODEL", "")
NIMA_BOT_NAME: str = os.environ.get("NIMA_BOT_NAME", "bot")

# ── API keys ──────────────────────────────────────────────────────────────────
OPENAI_API_KEY: str = os.environ.get("OPENAI_API_KEY", "")
ANTHROPIC_API_KEY: str = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_BASE_URL: str = os.environ.get(
    "ANTHROPIC_BASE_URL", "https://api.anthropic.com"
)
OPENAI_BASE_URL: str = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
VOYAGE_API_KEY: str = os.environ.get("VOYAGE_API_KEY", "")
NIMA_HMAC_KEY: str = os.environ.get("NIMA_HMAC_KEY", "")

# ── Logging ───────────────────────────────────────────────────────────────────
NIMA_LOG_LEVEL: str = os.environ.get("NIMA_LOG_LEVEL", "INFO").upper()

# ── Darwin / Darwinism ────────────────────────────────────────────────────────
DARWIN_THRESHOLD: float = _get_env_float("DARWIN_THRESHOLD", 0.85)
DARWIN_MAX_CLUSTER: int = _get_env_int("DARWIN_MAX_CLUSTER", 5)
DARWIN_MIN_TEXT: int = _get_env_int("DARWIN_MIN_TEXT", 20)

# ── Dream subsystem ───────────────────────────────────────────────────────────
NIMA_MAX_INSIGHTS: int = _get_env_int("NIMA_MAX_INSIGHTS", 500)
NIMA_MAX_PATTERNS: int = _get_env_int("NIMA_MAX_PATTERNS", 200)
NIMA_MAX_DREAM_LOG: int = _get_env_int("NIMA_MAX_DREAM_LOG", 100)
NIMA_DREAM_HOURS: int = _get_env_int("NIMA_DREAM_HOURS", 24)
NIMA_DREAM_MAX_MEMORIES: int = _get_env_int("NIMA_DREAM_MAX_MEMORIES", 500)

# ── Memory pruner ─────────────────────────────────────────────────────────────
_DEFAULT_CAPTURE_CLI = (Path(__file__).resolve().parents[1] / "scripts" / "capture.py")
NIMA_CAPTURE_CLI: str = os.environ.get(
    "NIMA_CAPTURE_CLI", str(_DEFAULT_CAPTURE_CLI) if _DEFAULT_CAPTURE_CLI.exists() else ""
)
NIMA_TRACKED_FILES: str = os.environ.get(
    "NIMA_TRACKED_FILES", "MEMORY.md,LILU_STATUS.md"
)


# ── API server ───────────────────────────────────────────────────────────
NIMA_API_PORT: int = _get_env_int("NIMA_API_PORT", 8766)
NIMA_API_HOST: str = os.environ.get("NIMA_API_HOST", "127.0.0.1")

# ── NER / memory graph ──────────────────────────────────────────────────
NER_ENABLED: bool = _get_env_bool("NER_ENABLED", True)
NIMA_NER_BACKFILL_LIMIT: int = _get_env_int("NIMA_NER_BACKFILL_LIMIT", 50)
NIMA_NER_BACKFILL_ENABLED: bool = _get_env_bool("NIMA_NER_BACKFILL_ENABLED", True)
def _get_entity_lifecycle_min_count() -> Optional[int]:
    raw = os.environ.get("ENTITY_LIFECYCLE_MIN_COUNT")
    if not raw:
        return None
    try:
        val = int(raw)
        if val < 0:
            raise ValueError(f"must be non-negative, got {val}")
        return val
    except ValueError as exc:
        raise ValueError(
            f"ENTITY_LIFECYCLE_MIN_COUNT={raw!r} is invalid: {exc}"
        ) from exc


ENTITY_LIFECYCLE_MIN_COUNT: Optional[int] = _get_entity_lifecycle_min_count()
# None = lifecycle phase detection disabled (no-op)

# ── RRF signal weights ────────────────────────────────────────────────────────
# Entity signal weight in RRF fusion; defaults to 1.0 (same weight as other signals).
# Only active when NER_ENABLED=1.
RRF_ENTITY_WEIGHT: float = _get_env_float("RRF_ENTITY_WEIGHT", 1.0)

# ── Delta scorer ─────────────────────────────────────────────────────────
DELTA_DECAY_RATE: float = _get_env_float("DELTA_DECAY_RATE", 0.01)
DELTA_GHOST_THRESH: float = _get_env_float("DELTA_GHOST_THRESH", 0.05)
DELTA_BATCH_SIZE: int = _get_env_int("DELTA_BATCH_SIZE", 500)
DELTA_DRY_RUN: bool = os.environ.get("DELTA_DRY_RUN", "0").strip() == "1"

# ── Affect modulation ────────────────────────────────────────────────────────
AFFECT_MODULATION_ENABLED: bool = _get_env_bool("AFFECT_MODULATION_ENABLED", True)

# ── Session key ──────────────────────────────────────────────────────────
OPENCLAW_SESSION_KEY: str = os.environ.get("OPENCLAW_SESSION_KEY", "cron")

# ── SOMNI consolidation (uncertainty-gated dream engine) ─────────────────
SOMNI_ENABLED: bool = _get_env_bool("SOMNI_ENABLED", True)
SOMNI_CONSOLIDATION_PERCENTILE: float = _get_env_float("SOMNI_CONSOLIDATION_PERCENTILE", 0.30)
SOMNI_SLEEP_LEARNING_RATE: float = _get_env_float("SOMNI_SLEEP_LEARNING_RATE", 0.03)
SOMNI_NOISE_STD: float = _get_env_float("SOMNI_NOISE_STD", 0.02)
SOMNI_SLEEP_EPOCHS: int = _get_env_int("SOMNI_SLEEP_EPOCHS", 3)
SOMNI_K_NEIGHBORS: int = _get_env_int("SOMNI_K_NEIGHBORS", 10)
SOMNI_MAX_DREAM_MEMORIES: int = _get_env_int("SOMNI_MAX_DREAM_MEMORIES", 20)
SOMNI_MIN_CLUSTER_SIZE: int = _get_env_int("SOMNI_MIN_CLUSTER_SIZE", 3)
SOMNI_VOLATILITY_WINDOW_HOURS: float = _get_env_float("SOMNI_VOLATILITY_WINDOW_HOURS", 2.0)

# Uncertainty component weights (must sum to 1.0)
SOMNI_W_ISOLATION: float = _get_env_float("SOMNI_W_ISOLATION", 0.30)
SOMNI_W_RECALL: float = _get_env_float("SOMNI_W_RECALL", 0.20)
SOMNI_W_HEBBIAN: float = _get_env_float("SOMNI_W_HEBBIAN", 0.20)
SOMNI_W_VOLATILITY: float = _get_env_float("SOMNI_W_VOLATILITY", 0.15)
SOMNI_W_DRIFT: float = _get_env_float("SOMNI_W_DRIFT", 0.15)

# ── Ollama endpoint ──────────────────────────────────────────────────
NIMA_OLLAMA_BASE_URL: str = os.environ.get("NIMA_OLLAMA_BASE_URL", "http://localhost:11434")
NIMA_AFFECT_MODEL: str = os.environ.get("NIMA_AFFECT_MODEL", "")

# ── Federation (PR4) ─────────────────────────────────────────────────
# Role: "disabled" (default), "leaf" (push to hub), or "hub" (accept leaf connections)
NIMA_FEDERATION_ROLE: str = os.environ.get("NIMA_FEDERATION_ROLE", "disabled")
NIMA_FEDERATION_HUB_URL: str = os.environ.get("NIMA_FEDERATION_HUB_URL", "")
NIMA_FEDERATION_NODE_ID: str = os.environ.get("NIMA_FEDERATION_NODE_ID", "")
NIMA_FEDERATION_ADMIN_NODE_ID: str = os.environ.get("NIMA_FEDERATION_ADMIN_NODE_ID", "nima-hub-admin")
NIMA_FEDERATION_SYNC_INTERVAL_SECS: int = _get_env_int("NIMA_FEDERATION_SYNC_INTERVAL_SECS", 10)
# How many seconds before JWT expiry the sync daemon refreshes
# proactively. Default 300 (5 min). Set higher if /token/refresh is
# slow on your hub; set lower only if you understand the trade-off.
NIMA_FEDERATION_JWT_REFRESH_WINDOW_SECS: int = _get_env_int(
    "NIMA_FEDERATION_JWT_REFRESH_WINDOW_SECS", 300
)
NIMA_FEDERATION_KEY_PATH: str = os.path.expanduser(os.environ.get(
    "NIMA_FEDERATION_KEY_PATH", str(NIMA_HOME / "federation" / "hub.key")
))

# ── Federation dedup (read-path semantic near-dedup) ─────────────────
# All three are read by nima_core.federation.hub_endpoints.retrieve().
# Enabled: master switch. Threshold: cosine similarity above which two
# rows collapse. Window multiplier: fetch top_k * N so the post-dedup
# trim still returns top_k results even under heavy collision.
NIMA_FEDERATION_DEDUP_ENABLED: bool = _get_env_bool("NIMA_FEDERATION_DEDUP_ENABLED", True)
NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD: float = _get_env_float(
    "NIMA_FEDERATION_DEDUP_COSINE_THRESHOLD", 0.92
)
NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER: int = _get_env_int(
    "NIMA_FEDERATION_DEDUP_WINDOW_MULTIPLIER", 2
)
NIMA_FEDERATION_PULL_LIMIT: int = _get_env_int("NIMA_FEDERATION_PULL_LIMIT", 100)
NIMA_GATEWAY_ID: str = os.environ.get("NIMA_GATEWAY_ID", "")

# ── PostgreSQL (federation hub) ───────────────────────────────────────────────
NIMA_PG_HOST: str = os.environ.get("NIMA_PG_HOST", "localhost")
NIMA_PG_PORT: int = _get_env_int("NIMA_PG_PORT", 5433)
NIMA_PG_DATABASE: str = os.environ.get("NIMA_PG_DATABASE", "nima")
NIMA_PG_USER: str = os.environ.get("NIMA_PG_USER", "nima")
NIMA_PG_PASSWORD: str = os.environ.get("NIMA_PG_PASSWORD", "")
# JWT lifetime issued to admitted nodes (seconds). Default 86400 (24h).
# Keep well above NIMA_FEDERATION_JWT_REFRESH_WINDOW_SECS.
NIMA_FEDERATION_JWT_TTL_SECS: int = _get_env_int("NIMA_FEDERATION_JWT_TTL_SECS", 86400)

# ── Retrieval tuning ─────────────────────────────────────────────────────────
# NIMA_RERANK=0 disables cross-encoder reranking server-wide (fast-path mode).
# Per-request skipRerank=False still obeys this flag — if NIMA_RERANK=0,
# reranking is skipped regardless of what the client sends.
NIMA_RERANK: bool = _get_env_bool("NIMA_RERANK", True)

# ── API keys (extended) ───────────────────────────────────────────────────────
DEEPINFRA_API_KEY: str = os.environ.get("DEEPINFRA_API_KEY", "")

# ── API server (extended) ─────────────────────────────────────────────────────
NIMA_REQUIRE_OLLAMA: bool = _get_env_bool("NIMA_REQUIRE_OLLAMA", False)
NIMA_DB_HEALTH_INTERVAL_SEC: int = _get_env_int("NIMA_DB_HEALTH_INTERVAL_SEC", 300)
NIMA_ENRICHMENT_WORKER_ENABLED: bool = _get_env_bool("NIMA_ENRICHMENT_WORKER_ENABLED", True)
NIMA_EMBEDDING_CACHE: bool = _get_env_bool("NIMA_EMBEDDING_CACHE", True)
NIMA_ENRICHMENT_INTERVAL_SEC: int = _get_env_int("NIMA_ENRICHMENT_INTERVAL_SEC", 60)
NIMA_ENRICHMENT_BATCH: int = _get_env_int("NIMA_ENRICHMENT_BATCH", 10)

# ── Monitoring ────────────────────────────────────────────────────────────────
NIMA_MONITOR_BOT_TOKEN: str = os.environ.get("NIMA_MONITOR_BOT_TOKEN", "")
NIMA_MONITOR_CHAT_ID: str = os.environ.get("NIMA_MONITOR_CHAT_ID", "")

# ── Hub NER (federation hub AGE knowledge graph) ─────────────────────────────
NIMA_HUB_NER_ENABLED: bool = _get_env_bool("NIMA_HUB_NER_ENABLED", True)
NIMA_HUB_NER_BATCH_SIZE: int = _get_env_int("NIMA_HUB_NER_BATCH_SIZE", 10)
NIMA_HUB_GRAPH_NAME: str = os.environ.get("NIMA_HUB_GRAPH_NAME", "nima_kg")

# ── Hub entity resolution (federation hub, post-NER) ─────────────────────────
# The resolver drains entity_resolution_pairs rows seeded by the pg_trgm
# trigger on entity_inventory. Thresholds apply to the combined score
# (0.40*trgm + 0.25*token + 0.10*prefix + 0.25*graph) computed per pair.
NIMA_HUB_ER_ENABLED: bool = _get_env_bool("NIMA_HUB_ER_ENABLED", True)
NIMA_HUB_ER_BATCH_SIZE: int = _get_env_int("NIMA_HUB_ER_BATCH_SIZE", 25)
NIMA_HUB_ER_THRESHOLD_AUTO: float = _get_env_float("NIMA_HUB_ER_THRESHOLD_AUTO", 0.85)
NIMA_HUB_ER_THRESHOLD_REVIEW: float = _get_env_float("NIMA_HUB_ER_THRESHOLD_REVIEW", 0.65)
NIMA_HUB_ER_CROSS_NAMESPACE: bool = _get_env_bool("NIMA_HUB_ER_CROSS_NAMESPACE", False)
