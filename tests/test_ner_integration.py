import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from nima_core.cognition.ner_extractor import KnowledgeMiner  # noqa: E402
from nima_core.cognition.ontology import NIMA_ONTOLOGY, VERSION  # noqa: E402
from nima_core.dream.consolidator import DreamConsolidator  # noqa: E402
from nima_core.llm_adapter import NIMALLMAdapter  # noqa: E402
from nima_core.storage.memory_graph import MemoryGraph  # noqa: E402


@pytest.fixture
def temp_db_path():
    with tempfile.TemporaryDirectory() as tmpdir:
        yield str(Path(tmpdir) / "memory_graph.db")


@pytest.fixture
def memory_graph(temp_db_path):
    return MemoryGraph(db_path=temp_db_path)


def test_nima_ontology_has_expected_structure():
    assert isinstance(VERSION, str)
    assert VERSION
    assert isinstance(NIMA_ONTOLOGY, dict)
    assert set(NIMA_ONTOLOGY) >= {"entity_types", "relation_types"}

    entity_types = NIMA_ONTOLOGY["entity_types"]
    relation_types = NIMA_ONTOLOGY["relation_types"]

    assert isinstance(entity_types, list)
    assert entity_types
    for entity_type in entity_types:
        assert set(entity_type) >= {"name", "description", "attributes"}
        assert isinstance(entity_type["name"], str)
        assert entity_type["name"]
        assert isinstance(entity_type["description"], str)
        assert isinstance(entity_type["attributes"], list)

    assert isinstance(relation_types, list)
    assert relation_types
    for relation_type in relation_types:
        assert set(relation_type) >= {"name", "description", "source_targets"}
        assert isinstance(relation_type["name"], str)
        assert relation_type["name"]
        assert isinstance(relation_type["description"], str)
        assert isinstance(relation_type["source_targets"], list)
        assert relation_type["source_targets"]
        for source_target in relation_type["source_targets"]:
            assert set(source_target) >= {"source", "target"}


def test_ner_extractor_can_be_instantiated_with_mock_llm():
    llm = mock.Mock()

    extractor = KnowledgeMiner(llm_client=llm, max_retries=3)

    assert extractor.llm is llm
    assert extractor.max_retries == 3


def test_nima_llm_adapter_exposes_chat_json_interface():
    adapter = NIMALLMAdapter()

    assert hasattr(adapter, "chat_json")
    assert callable(adapter.chat_json)


def test_memory_graph_exposes_ner_methods(memory_graph):
    assert hasattr(memory_graph, "apply_ner_enrichment")
    assert callable(memory_graph.apply_ner_enrichment)
    assert hasattr(memory_graph, "get_unenriched_memories")
    assert callable(memory_graph.get_unenriched_memories)


def test_ner_extractor_extracts_with_mock_llm_response():
    llm = mock.Mock()
    llm.chat_json.return_value = {
        "entities": [
            {
                "name": "Nova",
                "type": "Agent",
                "attributes": {"agent_type": "orchestrator"},
            },
            {
                "name": "NIMA",
                "type": "Project",
                "attributes": {"status": "active"},
            },
        ],
        "relations": [
            {
                "source": "Nova",
                "target": "NIMA",
                "type": "WORKS_ON",
                "fact": "Nova works on NIMA.",
            }
        ],
    }

    extractor = KnowledgeMiner(llm_client=llm)

    result = extractor.extract("Nova works on NIMA.", NIMA_ONTOLOGY)

    # NERExtractor._validate_and_clean lowercases entity names and relation
    # source/target so downstream dedup/equality checks are case-insensitive.
    # Ground-truth corpora use lowercase names, so the extractor mirrors that.
    assert result["entities"] == [
        {"name": "nova", "type": "Agent", "attributes": {"agent_type": "orchestrator"}, "confidence": 1.0},
        {"name": "nima", "type": "Project", "attributes": {"status": "active"}, "confidence": 1.0},
    ]
    assert result["relations"] == [
        {
            "source": "nova",
            "target": "nima",
            "type": "WORKS_ON",
            "fact": "Nova works on NIMA.",
            "confidence": 1.0,
        }
    ]
    llm.chat_json.assert_called_once()
    _, kwargs = llm.chat_json.call_args
    assert kwargs["temperature"] == 0.1
    assert kwargs["max_tokens"] == 4096
    assert len(kwargs["messages"]) == 2


def test_memory_graph_apply_ner_enrichment_and_get_unenriched_memories(memory_graph):
    with memory_graph._connect() as conn:
        pending_entity_id = memory_graph._get_or_create_entity(
            conn, "Pending Topic", "Concept"
        )
        memory_graph._upsert_memory_entity_link(conn, 7, pending_entity_id, "concept")

        second_pending_entity_id = memory_graph._get_or_create_entity(
            conn, "Other Topic", "Concept"
        )
        memory_graph._upsert_memory_entity_link(
            conn, 8, second_pending_entity_id, "concept"
        )
        conn.commit()

    assert sorted(memory_graph.get_unenriched_memories(limit=10)) == [7, 8]

    memory_graph.apply_ner_enrichment(
        7,
        {
            "entities": [
                {
                    "name": "Nova",
                    "type": "Agent",
                    "attributes": {"agent_type": "orchestrator"},
                },
                {
                    "name": "NIMA",
                    "type": "Project",
                    "attributes": {"status": "active"},
                },
            ],
            "relations": [
                {
                    "source": "Nova",
                    "target": "NIMA",
                    "type": "WORKS_ON",
                    "fact": "Nova works on NIMA.",
                }
            ],
        },
    )

    assert memory_graph.get_unenriched_memories(limit=10) == [8]

    with sqlite3.connect(memory_graph.db_path) as conn:
        nova_row = conn.execute(
            "SELECT type, extraction_method, attributes_json FROM entities WHERE name = ?",
            ("nova",),
        ).fetchone()
        nima_row = conn.execute(
            "SELECT type, extraction_method, attributes_json FROM entities WHERE name = ?",
            ("nima",),
        ).fetchone()
        edge_row = conn.execute(
            """
            SELECT source.name, target.name, edges.relationship, edges.ner_source, edges.fact, edges.directed
            FROM edges
            JOIN entities AS source ON source.id = edges.source_id
            JOIN entities AS target ON target.id = edges.target_id
            WHERE edges.relationship = ?
            """,
            ("WORKS_ON",),
        ).fetchone()
        enriched_rows = conn.execute(
            "SELECT enriched_at FROM memory_entities WHERE memory_id = ?",
            (7,),
        ).fetchall()

    assert nova_row is not None
    assert nova_row[0] == "Agent"
    assert nova_row[1] == "ner"
    assert json.loads(nova_row[2]) == {"agent_type": "orchestrator"}

    assert nima_row is not None
    assert nima_row[0] == "Project"
    assert nima_row[1] == "ner"
    assert json.loads(nima_row[2]) == {"status": "active"}

    assert edge_row == (
        "nova",
        "nima",
        "WORKS_ON",
        1,
        "Nova works on NIMA.",
        1,
    )
    assert enriched_rows
    assert all(row[0] for row in enriched_rows)


def test_memory_graph_marks_empty_ner_results_as_enriched(memory_graph):
    with memory_graph._connect() as conn:
        entity_id = memory_graph._get_or_create_entity(conn, "Noop Topic", "Concept")
        memory_graph._upsert_memory_entity_link(conn, 11, entity_id, "concept")
        conn.commit()

    assert memory_graph.get_unenriched_memories(limit=10) == [11]

    memory_graph.apply_ner_enrichment(11, {"entities": [], "relations": []})

    assert memory_graph.get_unenriched_memories(limit=10) == []


def test_dream_consolidator_backfills_pending_ner_memories():
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_path = Path(tmpdir)
        dream_db_path = tmp_path / "nima.sqlite"
        graph_db_path = tmp_path / "memory_graph.db"

        from nima_core.storage import open_nima_db
        from nima_core.storage.unified_db import get_unified_conn

        # Use open_nima_db so the DB is created in sqlean format — the
        # consolidator opens it with the same library and won't get
        # "database disk image is malformed" on write-back.
        _setup = open_nima_db(dream_db_path)
        _setup.execute(
            """
            CREATE TABLE IF NOT EXISTS episodes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                source TEXT,
                properties_json TEXT
            )
            """
        )
        _setup.execute(
            """
            INSERT INTO episodes (id, content, timestamp, source, properties_json)
            VALUES (?, ?, datetime('now'), ?, ?)
            """,
            (
                1,
                "Nova works on NIMA with Celeste.",
                "tester",
                json.dumps({"who": "tester", "importance": 0.9}),
            ),
        )
        _setup.commit()
        _setup.close()

        # Let get_unified_conn create the full schema (memory_nodes etc.),
        # then insert a pending row for the NER backfill to find.
        _mc = get_unified_conn(str(dream_db_path))
        _mc.execute(
            """INSERT OR IGNORE INTO memory_nodes
               (id, text, ner_status, created_at)
               VALUES (?, ?, ?, strftime('%s','now'))""",
            (1, "Nova works on NIMA with Celeste.", "pending"),
        )
        _mc.commit()
        _mc.close()

        graph = MemoryGraph(db_path=str(graph_db_path))
        with graph._connect() as conn:
            pending_entity_id = graph._get_or_create_entity(
                conn, "Seed Topic", "Concept"
            )
            graph._upsert_memory_entity_link(conn, 1, pending_entity_id, "concept")
            conn.commit()

        mocked_result = {
            "entities": [
                {
                    "name": "Nova",
                    "type": "Agent",
                    "attributes": {"agent_type": "orchestrator"},
                },
                {"name": "NIMA", "type": "Project", "attributes": {"status": "active"}},
            ],
            "relations": [
                {
                    "source": "Nova",
                    "target": "NIMA",
                    "type": "WORKS_ON",
                    "fact": "Nova works on NIMA.",
                }
            ],
        }

        with mock.patch(
            "nima_core.cognition.ner_extractor.NERExtractor.extract",
            return_value=mocked_result,
        ), mock.patch(
            "nima_core.config.SOMNI_ENABLED", False,
        ):
            consolidator = DreamConsolidator(
                db_path=dream_db_path,
                data_dir=tmp_path,
                memory_graph_path=graph_db_path,
                dry_run=False,
            )
            result = consolidator.run(hours=24, verbose=False)

        assert result["ner_backfill"]["requested"] == 1
        assert result["ner_backfill"]["processed"] == 1
        assert result["ner_backfill"]["enriched"] == 1
        assert result["ner_backfill"]["failed"] == 0

        # Consolidator now writes NER results to dream_db_path (nima.sqlite),
        # not to the legacy memory_graph.db. Verify via the same DB.
        _verify = get_unified_conn(str(dream_db_path))
        ner_status_row = _verify.execute(
            "SELECT ner_status FROM memory_nodes WHERE id = 1"
        ).fetchone()
        audit_row = _verify.execute(
            """
            SELECT entities_found, relations_found, latency_ms
            FROM ner_extraction_log
            WHERE memory_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (1,),
        ).fetchone()
        edge_row = _verify.execute(
            """
            SELECT relationship, ner_source, directed
            FROM edges
            WHERE relationship = ?
            """,
            ("WORKS_ON",),
        ).fetchone()
        _verify.close()

        assert ner_status_row is not None and ner_status_row[0] == "enriched"
        assert audit_row is not None
        assert audit_row[0] == 2
        assert audit_row[1] == 1
        assert isinstance(audit_row[2], int)
        assert edge_row == ("WORKS_ON", 1, 1)
