"""NIMA Core — Dynamic Affect System for AI agents."""

__version__ = "3.2.0"

# Episodic memory integration (optional - requires cognition.sparse_block_memory)
try:
    from .integrations.nima_episodic_integration import (
        LiluNIMAMemorySystem,
        NIMAVSABridge,
        create_memory_system,
    )

    HAS_EPISODIC = True
except ImportError:
    LiluNIMAMemorySystem = None
    NIMAVSABridge = None
    create_memory_system = None
    HAS_EPISODIC = False

from .cognition.dynamic_affect import (
    DynamicAffectSystem,
    AffectVector,
    get_affect_system,
)
from .cognition.personality_profiles import (
    PersonalityManager,
    get_profile,
    list_profiles,
)
from .cognition.emotion_detection import (
    map_emotions_to_affects,
    detect_affect_from_text,
)
from .cognition.response_modulator_v2 import (
    GenericResponseModulator,
    ResponseGuidance,
    modulate_response,
)
from .cognition.archetypes import (
    ARCHETYPES,
    get_archetype,
    list_archetypes,
    baseline_from_archetype,
    baseline_from_description,
)

# Infrastructure modules
from .logging_config import get_logger
from .metrics import (
    get_metrics,
    Timer,
    RECALL_QUERY_MS,
    RECALL_CACHE_HITS,
    AFFECT_UPDATE_MS,
    MEMORY_STORE_MS,
)
from .connection_pool import get_pool
from .cache import (
    CachedEmbedder,
    LRUEmbeddingCache,
    FastMemoryIndex,
    get_cached_embedder,
)

__all__ = [
    # Episodic memory (optional)
    "LiluNIMAMemorySystem",
    "NIMAVSABridge",
    "create_memory_system",
    "HAS_EPISODIC",
    # Core affect
    "DynamicAffectSystem",
    "AffectVector",
    "get_affect_system",
    "PersonalityManager",
    "get_profile",
    "list_profiles",
    "map_emotions_to_affects",
    "detect_affect_from_text",
    "GenericResponseModulator",
    "ResponseGuidance",
    "modulate_response",
    "ARCHETYPES",
    "get_archetype",
    "list_archetypes",
    "baseline_from_archetype",
    "baseline_from_description",
    "__version__",
    # Infrastructure
    "get_logger",
    "get_metrics",
    "Timer",
    "RECALL_QUERY_MS",
    "RECALL_CACHE_HITS",
    "AFFECT_UPDATE_MS",
    "MEMORY_STORE_MS",
    "get_pool",
    "CachedEmbedder",
    "LRUEmbeddingCache",
    "FastMemoryIndex",
    "get_cached_embedder",
]
# Memory pruner helpers (lazy import to avoid runpy warnings when executing
# `python -m nima_core.memory_pruner`). Import is deferred until first use so
# package import stays clean while still exposing a stable public API.
def run_pruner(*args, **kwargs):
    try:
        from .memory_pruner import run_pruner as _run_pruner
    except ImportError as exc:
        raise RuntimeError(
            "memory_pruner is unavailable in this installation; "
            "run it as `python -m nima_core.memory_pruner` or ensure optional "
            "pruner dependencies are installed"
        ) from exc

    return _run_pruner(*args, **kwargs)


def pruner_status(*args, **kwargs):
    try:
        from .memory_pruner import status as _pruner_status
    except ImportError as exc:
        raise RuntimeError(
            "memory_pruner is unavailable in this installation; "
            "run it as `python -m nima_core.memory_pruner --status` or ensure "
            "optional pruner dependencies are installed"
        ) from exc

    return _pruner_status(*args, **kwargs)


__all__.extend(["pruner_status", "run_pruner"])


def main():
    """CLI entry point — runs setup wizard."""
    import subprocess

    # Find and run install.sh from package directory
    import os

    pkg_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    install_script = os.path.join(pkg_dir, "install.sh")
    if os.path.exists(install_script):
        subprocess.run(["bash", install_script], cwd=pkg_dir)
    else:
        print("NIMA Core v" + __version__)
        print("Run ./install.sh from the nima-core directory to set up hooks.")
        print("Or manually copy hooks: cp -r openclaw_hooks/* ~/.openclaw/extensions/")
        print("Docs: https://nima-core.ai")
