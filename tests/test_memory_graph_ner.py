import json
import sqlite3

from nima_core.cognition.knowledge_miner import (
    KnowledgeEntity,
    KnowledgeExtractionResult,
    KnowledgeRelation,
    KnowledgeMiner,
)
from nima_core.storage.memory_graph import MemoryGraph


class FakeKnowledgeMiner(KnowledgeMiner):
    """Mock KnowledgeMiner for testing."""

    def __init__(self, result=None, error=None):
        super().__init__()
        self.result = result or KnowledgeExtractionResult()
        self.error = error

    def extract(self, text: str, source: str = "", timestamp: str = ""):
        if self.error:
            raise self.error
        return self.result


def test_extract_entities_falls_back_to_keywords(tmp_path):
    db_path = tmp_path / "memory_graph.db"
    graph = MemoryGraph(
        db_path=str(db_path),
        ner_extractor=FakeKnowledgeMiner(error=RuntimeError("offline")),
    )

    entities = graph.extract_entities("David felt excited about the NIMA memory graph.")

    assert "david" in entities["person"]
    assert "nima" in entities["topic"]
    assert "excitement" in entities["emotion"]


def test_build_from_memories_persists_ner_metadata(tmp_path):
    db_path = tmp_path / "memory_graph.db"
    graph = MemoryGraph(
        db_path=str(db_path),
        ner_extractor=FakeKnowledgeMiner(
            result=KnowledgeExtractionResult(
                entities=[
                    KnowledgeEntity("Nova", "Agent", {"role": "orchestrator"}),
                    KnowledgeEntity(
                        "NIMA Memory Graph", "Project", {"status": "active"}
                    ),
                ],
                relations=[
                    KnowledgeRelation(
                        source="Nova",
                        target="NIMA Memory Graph",
                        relation_type="WORKS_ON",
                        fact="Nova is implementing the NIMA memory graph integration.",
                    )
                ],
            )
        ),
    )

    stats = graph.build_from_memories(
        [
            {
                "what": "Nova is implementing the NIMA memory graph integration.",
                "who": "Nova",
                "timestamp": "2026-03-29T11:00:00",
            }
        ]
    )

    assert stats["entities_created"] >= 2
    assert stats["edges_created"] >= 1

    with sqlite3.connect(db_path) as conn:
        entity_row = conn.execute(
            "SELECT type, extraction_method, attributes_json FROM entities WHERE name = ?",
            ("nova",),
        ).fetchone()
        assert entity_row[0] == "person"
        assert entity_row[1] in ("llm", "keyword")
        assert json.loads(entity_row[2])["role"] == "orchestrator"

        edge_row = conn.execute(
            "SELECT relationship, ner_source, fact, directed FROM edges WHERE relationship = ?",
            ("WORKS_ON",),
        ).fetchone()
        assert edge_row == (
            "WORKS_ON",
            "llm",
            "Nova is implementing the NIMA memory graph integration.",
            1,
        )

        log_row = conn.execute(
            "SELECT status, relations_added FROM ner_extraction_log"
        ).fetchone()
        assert log_row == ("success", 1)
