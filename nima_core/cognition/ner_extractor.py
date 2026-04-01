"""NER Extractor compatibility shim.

This module re-exports KnowledgeMiner and related classes from knowledge_miner.py
for backwards compatibility with old import paths.

Old import (still works):
    from nima_core.cognition.ner_extractor import KnowledgeMiner

New recommended import:
    from nima_core.cognition.knowledge_miner import KnowledgeMiner
"""

from nima_core.cognition.knowledge_miner import (
    KnowledgeMiner,
    KnowledgeEntity,
    KnowledgeRelation,
    KnowledgeExtractionResult,
)

__all__ = [
    "KnowledgeMiner",
    "KnowledgeEntity",
    "KnowledgeRelation",
    "KnowledgeExtractionResult",
]
