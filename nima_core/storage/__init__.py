"""
NIMA Core — Storage Layer
==========================

Provides cognitive memory primitives for ACT-R temporal decay,
Hebbian associative learning, Bayesian confidence scoring, and
protocol governance.

NIMA 2.0: Uses unified SQLite database with sqlite-vec and GraphQLite extensions.
Legacy LadybugDB support removed.

Modules
-------
unified_db
    NIMA 2.0 unified SQLite database with all extensions (sqlite-vec, GraphQLite).
    Single-file storage replacing graph.sqlite + embedding_cache.db + LadybugDB.

hebbian_updater
    Hebbian edge-weight manager for the memory graph.  Strengthens
    associations between co-activated memories and decays unused edges.

bayesian_scorer
    Beta-distribution confidence scorer.  Tracks recall successes/failures
    and maintains a posterior confidence estimate per memory node.

protocol_store
    Constitutional governance layer.  Stores and retrieves ProtocolNodes:
    rules that govern agent reasoning, retrieved contextually by keyword/domain.

hyperbolic_memory
    Semantic memory using Poincaré ball embeddings for hierarchical
    knowledge representation (is-a relationships, taxonomies).

memory_graph
    SQLite-backed knowledge graph connecting memories through entities
    and relationships (people, topics, events, emotions).

graph_repository
    Atomic graph persistence layer with UPSERT operations and idempotency.

batch_rebuild
    Full graph rebuild workflow for initial construction or resets.

incremental_enrichment
    Online NER enrichment worker for incremental memory processing.

memory_manager
    Auto-prune old data, enforce memory limits, archive old memories
    and manage storage quotas.

persistent_memory
    Binary format persistence with auto-save and date-based checkpoints
    for VSA memory systems.

migration_manager
    Database schema migration manager with version tracking and
    transaction-safe migrations.

graph_constants
    Shared constants for entity extraction and graph operations.

Typical import::

    from nima_core.storage.unified_db import get_unified_conn, unified_retrieve
    from nima_core.storage.hebbian_updater import HebbianGraphUpdater
    from nima_core.storage.protocol_store  import ProtocolStore, seed_protocols
    from nima_core.storage.hyperbolic_memory import HyperbolicSemanticMemory
    from nima_core.storage.memory_graph import MemoryGraph
    from nima_core.storage.graph_repository import GraphRepository
    from nima_core.storage.batch_rebuild import BatchGraphRebuilder
    from nima_core.storage.incremental_enrichment import IncrementalEnricher
    from nima_core.storage.memory_manager import MemoryManager
    from nima_core.storage.persistent_memory import PersistentMemory
    from nima_core.storage.migration_manager import MigrationManager
"""

from .unified_db import (
    get_unified_conn,
    unified_retrieve,
    get_unified_graph,
    get_memory_with_entities,
    get_memories_by_entity,
    get_entity_relationships,
    store_knowledge_extraction,
)
from .hebbian_updater import HebbianGraphUpdater
from .protocol_store import ProtocolStore, seed_protocols
from .memory_graph import MemoryGraph
from .memory_manager import MemoryManager, MemoryLimits

from .graph_repository import GraphRepository
from .batch_rebuild import BatchGraphRebuilder
from .incremental_enrichment import IncrementalEnricher

# Optional: requires torch
try:
    from .persistent_memory import PersistentMemory, PersistenceConfig

    HAS_PERSISTENT = True
except ImportError:
    PersistentMemory = None  # type: ignore
    PersistenceConfig = None  # type: ignore
    HAS_PERSISTENT = False
try:
    from nima_core.experimental.hyperbolic_memory import (
        HyperbolicSemanticMemory,
        build_default_hierarchy,
    )

    HAS_HYPERBOLIC = True
except ImportError:
    HyperbolicSemanticMemory = None  # type: ignore
    build_default_hierarchy = None  # type: ignore
    HAS_HYPERBOLIC = False

__all__ = [
    # NIMA 2.0 Unified Database
    "get_unified_conn",
    "unified_retrieve",
    "get_unified_graph",
    # Knowledge Graph helpers
    "get_memory_with_entities",
    "get_memories_by_entity",
    "get_entity_relationships",
    "store_knowledge_extraction",
    # Core scoring primitives
    "HebbianGraphUpdater",
    # Protocol governance
    "ProtocolStore",
    "seed_protocols",
    # Memory architecture
    "HyperbolicSemanticMemory",
    "build_default_hierarchy",
    "MemoryGraph",
    "MemoryManager",
    "MemoryLimits",
    "PersistentMemory",
    "PersistenceConfig",
    # Refactored knowledge graph modules
    "GraphRepository",
    "BatchGraphRebuilder",
    "IncrementalEnricher",
    # Migration manager
    "MigrationManager",
]
