"""
KnowledgeMiner — backwards-compatible alias layer for NER/RE extraction.

This module re-exports the core extraction types under the legacy
``KnowledgeEntity / KnowledgeRelation / KnowledgeExtractionResult /
KnowledgeMiner`` names used by tests and external integrations.

The canonical implementation lives in :mod:`nima_core.cognition.ner_extractor`.
``KnowledgeMiner`` extends ``NERExtractor`` and adds an optional
``source`` / ``timestamp`` signature that the legacy callers expect while
still delegating all real work to ``NERExtractor``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from nima_core.cognition.ner_extractor import NERExtractor
from nima_core.cognition.ontology import NIMA_ONTOLOGY

logger = logging.getLogger(__name__)

__all__ = [
    "KnowledgeEntity",
    "KnowledgeRelation",
    "KnowledgeExtractionResult",
    "KnowledgeMiner",
]


# ---------------------------------------------------------------------------
# Data classes — identical structure to NEREntity / NERRelation / …
# but named for the legacy API.
# ---------------------------------------------------------------------------

@dataclass
class KnowledgeEntity:
    """A named entity extracted from text."""

    name: str
    entity_type: str
    attributes: Dict[str, Any] = field(default_factory=dict)


@dataclass
class KnowledgeRelation:
    """A directed relationship between two entities."""

    source: str
    target: str
    relation_type: str
    fact: str = ""


@dataclass
class KnowledgeExtractionResult:
    """Container for the full extraction output of one text chunk."""

    entities: List[KnowledgeEntity] = field(default_factory=list)
    relations: List[KnowledgeRelation] = field(default_factory=list)


# ---------------------------------------------------------------------------
# KnowledgeMiner — thin wrapper that exposes the legacy ``extract`` signature
# ---------------------------------------------------------------------------

class KnowledgeMiner(NERExtractor):
    """
    Named-entity / relation extractor with the legacy signature.

    Extends :class:`~nima_core.cognition.ner_extractor.NERExtractor` and
    overrides ``extract`` to accept an optional ``ontology`` positional
    argument *plus* optional ``source`` / ``timestamp`` keyword arguments
    so that callers from both the old and new API work without modification.

    When ``ontology`` is ``None`` the module-level :data:`NIMA_ONTOLOGY`
    is used as the default.
    """

    def extract(  # type: ignore[override]
        self,
        text: str,
        ontology: Optional[Dict[str, Any]] = None,
        source: Optional[str] = None,
        timestamp: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Extract entities and relations, using NIMA_ONTOLOGY when none given.

        Args:
            text: Input text chunk.
            ontology: Optional ontology dict.  Defaults to :data:`NIMA_ONTOLOGY`.
            source: Optional source label (reserved for metadata).
            timestamp: Optional ISO timestamp (reserved for metadata).

        Returns:
            ``{"entities": [...], "relations": [...]}``
        """
        # source and timestamp are reserved for future provenance tracking;
        # they do not affect extraction results.
        _ = source
        _ = timestamp
        return super().extract(text, ontology or NIMA_ONTOLOGY)
