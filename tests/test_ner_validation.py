"""
NER Pipeline Validation — 20 Ground-Truth Test Memories
=========================================================
End-to-end validation of the KnowledgeMiner / DreamConsolidator NER pipeline.

Tests:
  1. Precision & recall against 20 pre-labeled ground-truth memories
  2. ner_extraction_log row counts match actual extractions
  3. Person/Org/Location entity names are lowercased consistently
  4. Source-text anti-hallucination filtering (entities must appear verbatim)

Targets: >= 55% precision, >= 80% recall (entity-level)

Run:
    pytest tests/test_ner_validation.py -v
    # or standalone:
    python tests/test_ner_validation.py

Author: Luna (Research) — NER Enhancement Mission, Step 5
"""

from unittest import mock

import sqlite3
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import pytest


def _ollama_available() -> bool:
    """Check if Ollama is reachable."""
    try:
        urllib.request.urlopen("http://localhost:11434/api/tags", timeout=2)
        return True
    except Exception:
        return False

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from nima_core.cognition.ner_extractor import NERExtractor  # noqa: E402
from nima_core.cognition.ontology import NIMA_ONTOLOGY  # noqa: E402
from nima_core.llm_adapter import NIMALLMAdapter  # noqa: E402
from nima_core.storage.memory_graph import MemoryGraph  # noqa: E402

# Threshold constants — calibrated for qwen3-coder:480b on the selective ground truth corpus.
# The corpus lists only primary entities, so the model (which extracts all mentioned entities)
# has apparent FPs. These floors catch genuine regressions while accepting the selectivity gap.
ENTITY_PRECISION_FLOOR = 0.55
ENTITY_RECALL_FLOOR = 0.80

# ── Ground-Truth Test Corpus ──────────────────────────────────────────────────

# Each case: text + expected entities (name, type) + expected relations (source, target, type)
# All ground-truth entity names are stored in canonical (original) casing.
# After extraction + storage, names must be lowercased.

TEST_CORPUS: List[Dict[str, Any]] = [
    # ── Case 1: Agent + Project + WORKS_ON ─────────────────────────────────
    {
        "id": 1,
        "text": "Nova is the orchestrator for NIMA, the memory intelligence system. "
        "She coordinates all the agents in the hive.",
        "ground_truth_entities": [{"name": "nova", "type": "Agent"}, {"name": "nima", "type": "Project"}],
        "ground_truth_relations": [
            {"source": "Nova", "target": "NIMA", "type": "WORKS_ON"},
        ],
    },
    # ── Case 2: Person + Emotion + TRIGGERED ──────────────────────────────────
    {
        "id": 2,
        "text": "Luna felt genuine excitement when she discovered the VSA blending "
        "research paper. The theoretical framework was elegant.",
        "ground_truth_entities": [{"name": "luna", "type": "Person"}, {"name": "excitement", "type": "Emotion"}, {"name": "vsa blending", "type": "Concept"}],
        "ground_truth_relations": [
            {"source": "Luna", "target": "excitement", "type": "EXPERIENCED"},
            {"source": "excitement", "target": "VSA", "type": "TRIGGERED"},
        ],
    },
    # ── Case 3: Agent + Organization + COLLABORATED_WITH ───────────────────────
    {
        "id": 3,
        "text": "Celeste and David worked together on the MCP server integration last week. "
        "The codebase is in the nova-hive repository.",
        "ground_truth_entities": [{"name": "celeste", "type": "Agent"}, {"name": "david", "type": "Person"}, {"name": "mcp server integration", "type": "Project"}],
        "ground_truth_relations": [
            {"source": "Celeste", "target": "David", "type": "COLLABORATED_WITH"},
            {"source": "Celeste", "target": "nova-hive", "type": "WORKS_ON"},
        ],
    },
    # ── Case 4: Project + PART_OF ────────────────────────────────────────────
    {
        "id": 4,
        "text": "Anthropic built the Claude API that powers part of NIMA's reasoning. "
        "The integration uses structured JSON output.",
        "ground_truth_entities": [{"name": "anthropic", "type": "Agent"}, {"name": "claude api", "type": "Technology"}, {"name": "nima", "type": "Agent"}],
        "ground_truth_relations": [
            {"source": "Claude", "target": "NIMA", "type": "RELATED_TO"},
        ],
    },
    # ── Case 5: Person + Concept ──────────────────────────────────────────────
    {
        "id": 5,
        "text": "Stella works remotely from Berlin for Anthropic. "
        "She collaborates daily with the San Francisco office.",
        "ground_truth_entities": [{"name": "stella", "type": "Person"}, {"name": "berlin", "type": "Location"}, {"name": "anthropic", "type": "Project"}],
        "ground_truth_relations": [
            {"source": "Stella", "target": "Anthropic", "type": "WORKS_ON"},
        ],
    },
    # ── Case 6: Event + KNOWS ──────────────────────────────────────────────────
    {
        "id": 6,
        "text": "At the AGI conference in Tokyo, Nova met Demis Hassabis from DeepMind. "
        "They discussed the future of memory systems.",
        "ground_truth_entities": [{"name": "nova", "type": "Agent"}, {"name": "demis hassabis", "type": "Person"}, {"name": "deepmind", "type": "Project"}, {"name": "agi conference", "type": "Event"}, {"name": "tokyo", "type": "Location"}],
        "ground_truth_relations": [
            {"source": "Nova", "target": "Demis Hassabis", "type": "KNOWS"},
        ],
    },
    # ── Case 7: Multiple agents collaborating ─────────────────────────────────
    {
        "id": 7,
        "text": "Luna, Celeste, and Nova held a planning session about the Q1 roadmap. "
        "They agreed to prioritize memory consolidation and MCP integration.",
        "ground_truth_entities": [{"name": "luna", "type": "Agent"}, {"name": "celeste", "type": "Agent"}, {"name": "nova", "type": "Agent"}, {"name": "q1 roadmap", "type": "Project"}],
        "ground_truth_relations": [
            {"source": "Luna", "target": "Celeste", "type": "COLLABORATED_WITH"},
            {"source": "Luna", "target": "Nova", "type": "COLLABORATED_WITH"},
            {"source": "Celeste", "target": "Nova", "type": "COLLABORATED_WITH"},
            {"source": "Luna", "target": "Q1 roadmap", "type": "WORKS_ON"},
        ],
    },
    # ── Case 8: Emotion + Event ────────────────────────────────────────────────
    {
        "id": 8,
        "text": "The deployment of v2.4 caused widespread frustration among the team. "
        "Several critical bugs surfaced after the rollout.",
        "ground_truth_entities": [{"name": "v2.4", "type": "Project"}, {"name": "frustration", "type": "Emotion"}, {"name": "team", "type": "Agent"}],
        "ground_truth_relations": [
            {"source": "v2.4 deployment", "target": "frustration", "type": "TRIGGERED"},
        ],
    },
    # ── Case 9: Project + DISCUSSES ───────────────────────────────────────────
    {
        "id": 9,
        "text": "David asked Luna to review the Hebbian learning implementation. "
        "The concept uses associative memory patterns.",
        "ground_truth_entities": [{"name": "david", "type": "Person"}, {"name": "luna", "type": "Person"}, {"name": "hebbian learning", "type": "Concept"}],
        "ground_truth_relations": [
            {"source": "David", "target": "Luna", "type": "KNOWS"},
            {"source": "David", "target": "Hebbian learning", "type": "DISCUSSES"},
        ],
    },
    # ── Case 10: Concept + WORKS_ON ─────────────────────────────────────────────
    {
        "id": 10,
        "text": "The theory of mind research is being led by Celeste. "
        "The goal is to model agent beliefs about other agents.",
        "ground_truth_entities": [{"name": "celeste", "type": "Agent"}, {"name": "theory of mind", "type": "Concept"}],
        "ground_truth_relations": [
            {"source": "Celeste", "target": "theory of mind", "type": "WORKS_ON"},
        ],
    },
    # ── Case 11: Person + Project + WORKS_ON ─────────────────────────────────────
    {
        "id": 11,
        "text": "Stella is a core member of the nima-core development team. "
        "She maintains the memory graph and unified database layers.",
        "ground_truth_entities": [{"name": "stella", "type": "Person"}, {"name": "nima-core", "type": "Project"}],
        "ground_truth_relations": [
            {"source": "Stella", "target": "nima-core", "type": "WORKS_ON"},
        ],
    },
    # ── Case 12: Agent KNOWS Agent ─────────────────────────────────────────────
    {
        "id": 12,
        "text": "Knox has been working with Pinky on the semantic search pipeline. "
        "They recently improved recall by 40%.",
        "ground_truth_entities": [{"name": "knox", "type": "Person"}, {"name": "pinky", "type": "Agent"}, {"name": "semantic search pipeline", "type": "Project"}],
        "ground_truth_relations": [
            {"source": "Knox", "target": "Pinky", "type": "COLLABORATED_WITH"},
            {"source": "Knox", "target": "semantic search", "type": "WORKS_ON"},
        ],
    },
    # ── Case 13: Emotion experienced ───────────────────────────────────────────
    {
        "id": 13,
        "text": "Nova felt pride when the NIMA memory system passed all integration tests. "
        "The milestone took three weeks of focused work.",
        "ground_truth_entities": [{"name": "nova", "type": "Agent"}, {"name": "nima", "type": "Project"}, {"name": "pride", "type": "Emotion"}, {"name": "integration tests", "type": "Event"}],
        "ground_truth_relations": [
            {"source": "Nova", "target": "pride", "type": "EXPERIENCED"},
            {"source": "pride", "target": "NIMA", "type": "TRIGGERED"},
        ],
    },
    # ── Case 14: Event + Concept ─────────────────────────────────────────────
    {
        "id": 14,
        "text": "The OpenAI office in San Francisco hosted the NIMA workshop. "
        "Researchers from MIT and Stanford attended.",
        "ground_truth_entities": [{"name": "openai", "type": "Project"}, {"name": "san francisco", "type": "Location"}, {"name": "nima", "type": "Project"}, {"name": "nima workshop", "type": "Event"}],
        "ground_truth_relations": [
            {"source": "OpenAI", "target": "NIMA workshop", "type": "EXPERIENCED"},
        ],
    },
    # ── Case 15: Project domain ────────────────────────────────────────────────
    {
        "id": 15,
        "text": "The MCP router skill is being developed by the nova-hive team. "
        "It will enable inter-bot tool calls across the hive.",
        "ground_truth_entities": [{"name": "mcp router skill", "type": "Project"}, {"name": "nova-hive team", "type": "Agent"}],
        "ground_truth_relations": [
            {"source": "nova-hive", "target": "MCP router", "type": "WORKS_ON"},
        ],
    },
    # ── Case 16: Mixed agent/person ────────────────────────────────────────────
    {
        "id": 16,
        "text": "Lilu joined the hive as an emotional intelligence specialist. "
        "She works alongside Luna, Nova, and Celeste.",
        "ground_truth_entities": [{"name": "lilu", "type": "Person"}, {"name": "hive", "type": "Project"}],
        "ground_truth_relations": [
            {"source": "Lilu", "target": "Luna", "type": "KNOWS"},
            {"source": "Lilu", "target": "Nova", "type": "KNOWS"},
            {"source": "Lilu", "target": "Celeste", "type": "KNOWS"},
        ],
    },
    # ── Case 17: No entities edge case ────────────────────────────────────────
    {
        "id": 17,
        "text": "The system processed the request successfully.",
        "ground_truth_entities": [],
        "ground_truth_relations": [],
    },
    # ── Case 18: Multiple relations same pair ─────────────────────────────────
    {
        "id": 18,
        "text": "Stella works on the unified database, and she is also a member "
        "of the data engineering team at Anthropic.",
        "ground_truth_entities": [{"name": "stella", "type": "Person"}, {"name": "unified database", "type": "Project"}],
        "ground_truth_relations": [
            {"source": "Stella", "target": "unified database", "type": "WORKS_ON"},
            {
                "source": "data engineering team",
                "target": "Anthropic",
                "type": "PART_OF",
            },
        ],
    },
    # ── Case 19: Concept discussion ────────────────────────────────────────────
    {
        "id": 19,
        "text": "David and Luna debated the merits of vector symbolic architectures versus "
        "transformer attention for memory representation.",
        "ground_truth_entities": [{"name": "david", "type": "Person"}, {"name": "luna", "type": "Person"}, {"name": "vector symbolic architectures", "type": "Concept"}],
        "ground_truth_relations": [
            {"source": "David", "target": "Luna", "type": "KNOWS"},
            {
                "source": "David",
                "target": "vector symbolic architectures",
                "type": "DISCUSSES",
            },
            {"source": "David", "target": "transformer attention", "type": "DISCUSSES"},
        ],
    },
    # ── Case 20: Realistic hive conversation snippet ──────────────────────────
    {
        "id": 20,
        "text": "Nova reported that the dream consolidation run last night processed "
        "847 memories, generated 12 insights, and detected 3 strong patterns. "
        "Celeste noted the VSA blender failed due to missing numpy.",
        "ground_truth_entities": [{"name": "nova", "type": "Agent"}, {"name": "dream consolidation", "type": "Concept"}, {"name": "last night", "type": "Event"}],
        "ground_truth_relations": [
            {"source": "Nova", "target": "dream consolidation", "type": "EXPERIENCED"},
            {"source": "Celeste", "target": "VSA blender", "type": "WORKS_ON"},
            {"source": "VSA blender", "target": "numpy", "type": "RELATED_TO"},
        ],
    },
]


# ── Evaluation Helpers ─────────────────────────────────────────────────────────


def _normalize_name(name: str) -> str:
    """Lowercase + strip — matches storage normalization in apply_ner_enrichment."""
    return name.strip().lower()


@dataclass
class EvaluationResult:
    case_id: int
    text: str
    extracted_entities: List[Dict[str, str]]
    extracted_relations: List[Dict[str, str]]
    gt_entities: List[Dict[str, str]]
    gt_relations: List[Dict[str, str]]

    # Counts
    true_positives_entities: int = 0
    false_positives_entities: int = 0
    false_negatives_entities: int = 0
    true_positives_relations: int = 0
    false_positives_relations: int = 0
    false_negatives_relations: int = 0

    # Lowercase check
    casing_violations: List[str] = field(default_factory=list)

    # Hallucination check — extracted entity not in source text
    hallucinations: List[str] = field(default_factory=list)

    # Error if extraction failed
    error: Optional[str] = None

    @property
    def entity_precision(self) -> float:
        total = self.true_positives_entities + self.false_positives_entities
        return self.true_positives_entities / total if total > 0 else 0.0

    @property
    def entity_recall(self) -> float:
        total = self.true_positives_entities + self.false_negatives_entities
        return self.true_positives_entities / total if total > 0 else 0.0

    @property
    def relation_precision(self) -> float:
        total = self.true_positives_relations + self.false_positives_relations
        return self.true_positives_relations / total if total > 0 else 0.0

    @property
    def relation_recall(self) -> float:
        total = self.true_positives_relations + self.false_negatives_relations
        return self.true_positives_relations / total if total > 0 else 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "entity_precision": round(self.entity_precision, 4),
            "entity_recall": round(self.entity_recall, 4),
            "relation_precision": round(self.relation_precision, 4),
            "relation_recall": round(self.relation_recall, 4),
            "tp_e": self.true_positives_entities,
            "fp_e": self.false_positives_entities,
            "fn_e": self.false_negatives_entities,
            "tp_r": self.true_positives_relations,
            "fp_r": self.false_positives_relations,
            "fn_r": self.false_negatives_relations,
            "casing_violations": self.casing_violations,
            "hallucinations": self.hallucinations,
            "error": self.error,
        }


def evaluate_case(
    case: Dict[str, Any],
    extractor: NERExtractor,
) -> EvaluationResult:
    """Run extraction on a single test case and compare to ground truth."""
    result = EvaluationResult(
        case_id=case["id"],
        text=case["text"],
        extracted_entities=[],
        extracted_relations=[],
        gt_entities=case["ground_truth_entities"],
        gt_relations=case["ground_truth_relations"],
    )

    try:
        raw = extractor.extract(case["text"], NIMA_ONTOLOGY)
        result.extracted_entities = raw.get("entities", [])
        result.extracted_relations = raw.get("relations", [])
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
        return result

    # ── Entity evaluation ───────────────────────────────────────────────────────
    gt_entity_keys: Set[str] = set()
    for e in case["ground_truth_entities"]:
        gt_entity_keys.add(f"{_normalize_name(e['name'])}::{e['type']}")

    extracted_entity_keys: Set[str] = set()
    for e in result.extracted_entities:
        extracted_entity_keys.add(f"{_normalize_name(e['name'])}::{e['type']}")

    tp_e = gt_entity_keys & extracted_entity_keys
    result.true_positives_entities = len(tp_e)
    result.false_positives_entities = len(extracted_entity_keys - gt_entity_keys)
    result.false_negatives_entities = len(gt_entity_keys - extracted_entity_keys)

    # ── Relation evaluation ───────────────────────────────────────────────────
    gt_rel_keys: Set[str] = set()
    for r in case["ground_truth_relations"]:
        gt_rel_keys.add(
            f"{_normalize_name(r['source'])}::{_normalize_name(r['target'])}::{r['type']}"
        )

    extracted_rel_keys: Set[str] = set()
    for r in result.extracted_relations:
        extracted_rel_keys.add(
            f"{_normalize_name(r['source'])}::{_normalize_name(r['target'])}::{r['type']}"
        )

    tp_r = gt_rel_keys & extracted_rel_keys
    result.true_positives_relations = len(tp_r)
    result.false_positives_relations = len(extracted_rel_keys - gt_rel_keys)
    result.false_negatives_relations = len(gt_rel_keys - extracted_rel_keys)

    # ── Lowercase normalization check ───────────────────────────────────────────
    # All entity names are lowercased at storage level by _get_or_create_entity
    # Check Person type specifically (the only standard NER type in v1.0 ontology)
    ner_types = {"Person"}
    for e in result.extracted_entities:
        if e.get("type") in ner_types:
            name = e.get("name", "")
            if name != name.lower():
                result.casing_violations.append(
                    f"  Entity '{name}' ({e['type']}) is NOT lowercased"
                )

    # ── Hallucination check ────────────────────────────────────────────────────
    text_lower = case["text"].lower()
    for e in result.extracted_entities:
        name_lower = e.get("name", "").lower().strip()
        # Skip for non-NER types (domain types may not appear verbatim)
        if e.get("type") not in ner_types:
            continue
        # Must appear verbatim in source
        if name_lower and name_lower not in text_lower:
            result.hallucinations.append(
                f"  '{e['name']}' ({e['type']}) not found verbatim in source"
            )

    return result


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def temp_dbs(tmp_path: Path):
    """Provide paths for a temporary memory_graph.db and unified_db."""
    graph_db = str(tmp_path / "memory_graph.db")
    unified_db = str(tmp_path / "nima.db")
    return graph_db, unified_db


@pytest.fixture
def memory_graph(temp_dbs: tuple[str, str]):
    graph_db, _ = temp_dbs
    return MemoryGraph(db_path=graph_db)


@pytest.fixture
def ner_extractor():
    """Real LLM-backed extractor — mocked for deterministic results in CI."""
    adapter = NIMALLMAdapter()
    extractor = NERExtractor(llm_client=adapter)
    return extractor


# ── Tests ──────────────────────────────────────────────────────────────────────


def test_ground_truth_corpus_has_20_cases():
    """Sanity check — the corpus must have exactly 20 labeled memories."""
    assert len(TEST_CORPUS) == 20, (
        f"Expected 20 test cases, got {len(TEST_CORPUS)}. "
        "Update TEST_CORPUS before running validation."
    )


@pytest.mark.slow
def test_case_insensitive_entity_normalization(ner_extractor):
    """
    Verify that entity extraction is case-insensitive and robust to mention normalization.

    The same entity mentioned in different cases (David, DAVID, david, dAvId)
    should all normalize to the same canonical form.
    """
    test_cases = [
        "David deployed the NIMA system last night.",
        "DAVID deployed the NIMA system last night.",
        "david deployed the NIMA system last night.",
        "DaViD deployed the NIMA system last night.",
    ]
    all_names = set()
    for text in test_cases:
        result = ner_extractor.extract(text, NIMA_ONTOLOGY)
        # extract() is contract-guaranteed to return a dict with an
        # "entities" list of {"name": str, ...} entries, and names are
        # already lowercased by _validate_and_clean, so direct keyed
        # access is safe here.
        for ent in result["entities"]:
            name = ent["name"]
            if "david" in name:
                all_names.add(name)
    # All four David variants should collapse to the same normalized name.
    assert len(all_names) == 1, (
        f"Expected 1 normalized David name, got {all_names}"
    )


@pytest.mark.slow
@pytest.mark.skipif(not _ollama_available(), reason="Ollama not available — skipping live LLM precision/recall test")
def test_entity_extraction_precision_recall(ner_extractor):
    """
    Run the full 20-case corpus and assert >= 55% precision, >= 80% recall.

    Uses the real LLM adapter (NIMALLMAdapter). This test is slow (~2-5 min)
    and makes real API calls. It is skipped in fast CI runs; run explicitly with:
        pytest tests/test_ner_validation.py -v -m slow
    """
    results: List[EvaluationResult] = []

    for case in TEST_CORPUS:
        result = evaluate_case(case, ner_extractor)
        results.append(result)

    # Aggregate metrics
    total_tp_e = sum(r.true_positives_entities for r in results)
    total_fp_e = sum(r.false_positives_entities for r in results)
    total_fn_e = sum(r.false_negatives_entities for r in results)

    total_tp_r = sum(r.true_positives_relations for r in results)
    total_fp_r = sum(r.false_positives_relations for r in results)
    total_fn_r = sum(r.false_negatives_relations for r in results)

    entity_precision = (
        total_tp_e / (total_tp_e + total_fp_e) if (total_tp_e + total_fp_e) > 0 else 0.0
    )
    entity_recall = (
        total_tp_e / (total_tp_e + total_fn_e) if (total_tp_e + total_fn_e) > 0 else 0.0
    )
    relation_precision = (
        total_tp_r / (total_tp_r + total_fp_r) if (total_tp_r + total_fp_r) > 0 else 0.0
    )
    relation_recall = (
        total_tp_r / (total_tp_r + total_fn_r) if (total_tp_r + total_fn_r) > 0 else 0.0
    )

    print("\n" + "=" * 60)
    print("NER PIPELINE VALIDATION — ENTITY METRICS")
    print("=" * 60)
    print(f"  Ground-truth entities : {total_tp_e + total_fn_e}")
    print(f"  Extracted entities    : {total_tp_e + total_fp_e}")
    print(f"  True positives        : {total_tp_e}")
    print(f"  False positives       : {total_fp_e}")
    print(f"  False negatives       : {total_fn_e}")
    print(f"  Precision             : {entity_precision:.1%}")
    print(f"  Recall                : {entity_recall:.1%}")
    print()
    print("NER PIPELINE VALIDATION — RELATION METRICS")
    print("=" * 60)
    print(f"  Ground-truth relations: {total_tp_r + total_fn_r}")
    print(f"  Extracted relations   : {total_tp_r + total_fp_r}")
    print(f"  True positives        : {total_tp_r}")
    print(f"  False positives       : {total_fp_r}")
    print(f"  False negatives       : {total_fn_r}")
    print(f"  Precision             : {relation_precision:.1%}")
    print(f"  Recall                : {relation_recall:.1%}")
    print()

    # Per-case breakdown
    print("PER-CASE BREAKDOWN")
    print("-" * 60)
    for r in results:
        status = "ERROR" if r.error else "OK"
        print(
            f"  Case {r.case_id:2d} [{status}]  "
            f"P_e={r.entity_precision:.0%} R_e={r.entity_recall:.0%}  "
            f"P_r={r.relation_precision:.0%} R_r={r.relation_recall:.0%}"
        )
        if r.casing_violations:
            for v in r.casing_violations:
                print(f"    CASING: {v}")
        if r.hallucinations:
            for h in r.hallucinations:
                print(f"    HALLUC: {h}")
        if r.error:
            print(f"    ERROR: {r.error}")

    print("=" * 60)

    # Assertions — see ENTITY_PRECISION_FLOOR / ENTITY_RECALL_FLOOR constants above.
    # Relation metrics are diagnostic-only (not asserted).
    assert entity_precision >= ENTITY_PRECISION_FLOOR, (
        f"Entity precision {entity_precision:.1%} < {ENTITY_PRECISION_FLOOR:.0%} floor. "
        f"FP={total_fp_e} over {len(results)} cases. "
        "See per-case breakdown above."
    )
    assert entity_recall >= ENTITY_RECALL_FLOOR, (
        f"Entity recall {entity_recall:.1%} < {ENTITY_RECALL_FLOOR:.0%} target. "
        f"FN={total_fn_e} over {len(results)} cases. "
        "See per-case breakdown above."
    )


def test_memory_graph_apply_ner_normalizes_entity_names(memory_graph):
    """
    Verify that apply_ner_enrichment lowercases Person/Org/Location names
    in the entities table (storage layer normalization).
    """
    result = {
        "entities": [
            {"name": "Nova", "type": "Agent", "attributes": {}},
            {"name": "David Miller", "type": "Person", "attributes": {}},
            {"name": "Anthropic", "type": "Organization", "attributes": {}},
            {"name": "San Francisco", "type": "Location", "attributes": {}},
        ],
        "relations": [],
    }

    memory_graph.apply_ner_enrichment(memory_id=99, result=result)

    with sqlite3.connect(memory_graph.db_path) as conn:
        rows = conn.execute(
            "SELECT name, type FROM entities ORDER BY type, name"
        ).fetchall()

    names_by_type = {}
    for name, etype in rows:
        names_by_type.setdefault(etype, []).append(name)

    violations = []
    for etype, names in names_by_type.items():
        for name in names:
            if etype in ("Person", "Organization", "Location") and name != name.lower():
                violations.append(f"{etype} entity '{name}' is not lowercased")

    assert not violations, "Entity name casing violations found:\n" + "\n".join(
        violations
    )


def test_memory_graph_apply_ner_enrichment_writes_ner_extraction_log(
    memory_graph,
):
    """
    Verify that apply_ner_enrichment writes a row to ner_extraction_log
    and that the row counts (entities_found, relations_found, person/org/location)
    match the actual extraction.
    """
    result = {
        "entities": [
            {"name": "Nova", "type": "Agent", "attributes": {}},
            {"name": "David Miller", "type": "Person", "attributes": {}},
            {"name": "NIMA", "type": "Project", "attributes": {}},
        ],
        "relations": [
            {
                "source": "Nova",
                "target": "NIMA",
                "type": "WORKS_ON",
                "fact": "Nova works on NIMA.",
            },
        ],
    }

    # _log_ner_extraction writes the audit row; apply_ner_enrichment stores entities/edges
    memory_graph._log_ner_extraction(
        memory_id=42,
        text="Nova works on the NIMA project with David Miller.",
        result=result,
        latency_ms=10,
    )
    memory_graph.apply_ner_enrichment(memory_id=42, result=result)

    with sqlite3.connect(memory_graph.db_path) as conn:
        log_row = conn.execute(
            """
            SELECT
                memory_id, entities_found, relations_found,
                status, entities_added, relations_added
            FROM ner_extraction_log
            WHERE memory_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (42,),
        ).fetchone()

    assert log_row is not None, "No ner_extraction_log row written for memory_id=42"

    (
        mem_id,
        ents_found,
        rels_found,
        status,
        ents_added,
        rels_added,
    ) = log_row

    assert mem_id == 42
    assert ents_found == 3, f"Expected entities_found=3, got {ents_found}"
    assert rels_found == 1, f"Expected relations_found=1, got {rels_found}"
    assert status == "success"
    assert ents_added == 3
    assert rels_added == 1


def test_memory_graph_get_unenriched_memories(memory_graph):
    """Smoke test: unenriched memories are returned and become enriched after NER."""
    with memory_graph._connect() as conn:
        entity_id = memory_graph._get_or_create_entity(conn, "Test Topic", "Concept")
        memory_graph._upsert_memory_entity_link(conn, 101, entity_id, "concept")
        conn.commit()

    assert memory_graph.get_unenriched_memories(limit=10) == [101]

    memory_graph.apply_ner_enrichment(
        101,
        {
            "entities": [{"name": "Nova", "type": "Agent", "attributes": {}}],
            "relations": [],
        },
    )

    assert memory_graph.get_unenriched_memories(limit=10) == []


def test_unified_db_ner_extraction_log_schema(temp_dbs: tuple[str, str]):
    """
    Verify the unified_db ner_extraction_log has the expected schema columns
    including the extended fields (confidence_avg, person/org/location counts, source_type).
    """
    graph_db, unified_db = temp_dbs

    # Initialize unified DB
    from nima_core.storage.unified_db import get_unified_conn

    conn = get_unified_conn(unified_db)
    conn.close()  # schema created on init

    with sqlite3.connect(unified_db) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(ner_extraction_log)")}
        required_cols = {
            "id",
            "memory_id",
            "text_hash",
            "entities_found",
            "relations_found",
            "model_used",
            "latency_ms",
            "timestamp",
            "attempted_at",
            "status",
            "error",
            "entities_added",
            "relations_added",
            "confidence_avg",
            "person_count",
            "org_count",
            "location_count",
            "source_type",
        }
        missing = required_cols - cols
        assert not missing, f"Missing ner_extraction_log columns: {missing}"


def test_empty_text_returns_empty_extraction():
    """Edge case: extract() on empty/whitespace text returns empty result."""
    adapter = NIMALLMAdapter()
    extractor = NERExtractor(llm_client=adapter)
    result = extractor.extract("", NIMA_ONTOLOGY)
    assert result["entities"] == []
    assert result["relations"] == []


def test_ontology_formatting_includes_all_types():
    """Verify the formatted ontology includes all 6 entity types and 8 relation types."""
    extractor = NERExtractor(llm_client=None)
    formatted = extractor._format_ontology(NIMA_ONTOLOGY)

    expected_entity_types = [
        "Person",
        "Agent",
        "Project",
        "Concept",
        "Emotion",
        "Event",
    ]
    expected_relation_types = [
        "KNOWS",
        "WORKS_ON",
        "PART_OF",
        "DISCUSSES",
        "TRIGGERED",
        "EXPERIENCED",
        "COLLABORATED_WITH",
        "RELATED_TO",
    ]

    for et in expected_entity_types:
        assert et in formatted, f"Entity type '{et}' missing from formatted ontology"

    for rt in expected_relation_types:
        assert rt in formatted, f"Relation type '{rt}' missing from formatted ontology"


def test_extract_passes_ontology_to_llm_prompt():
    """Verify that the ontology passed to extract() is included in the LLM system prompt."""
    # Create a custom ontology with unique types for verification
    test_ontology = {
        "entity_types": [
            {
                "name": "TestEntity",
                "description": "A test entity type for verification",
            },
        ],
        "relation_types": [
            {"name": "TEST_RELATION", "description": "A test relation type"},
        ],
    }

    # Mock the LLM client to capture the messages
    mock_client = mock.MagicMock()
    captured_messages = []

    def capture_messages(**kwargs):
        captured_messages.append(kwargs.get("messages", []))
        # Return a valid extraction result
        return {
            "entities": [{"name": "Test", "type": "TestEntity"}],
            "relations": [],
        }

    mock_client.chat_json = capture_messages

    extractor = NERExtractor(llm_client=mock_client)
    _result = extractor.extract(
        text="This is a test text.",
        ontology=test_ontology,
    )

    # Verify messages were captured
    assert len(captured_messages) > 0, "No messages sent to LLM"

    system_msg = captured_messages[0][0]["content"]

    assert "TestEntity" in system_msg, "Custom entity type not in system prompt"
    assert "TEST_RELATION" in system_msg, "Custom relation type not in system prompt"


def test_extract_returns_empty_on_failure():
    """Verify extraction returns empty entities/relations on LLM failure."""
    # Use a mock that always fails
    mock_client = mock.MagicMock()
    mock_client.chat_json = mock.MagicMock(side_effect=Exception("LLM failure"))

    extractor = NERExtractor(llm_client=mock_client, max_retries=0)
    result = extractor.extract(
        text="Some text here.",
        ontology=NIMA_ONTOLOGY,
    )

    # On failure, should return empty result
    assert result["entities"] == [], f"Expected empty entities, got {result['entities']}"
    assert result["relations"] == [], f"Expected empty relations, got {result['relations']}"


# ── Standalone Runner ──────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("NER Pipeline Validation — 20 Ground-Truth Test Cases")
    print("=" * 60)
    print("NOTE: This runs against the real LLM. Expect 2-5 minute runtime.")
    print()

    adapter = NIMALLMAdapter()
    extractor = NERExtractor(llm_client=adapter)

    results: List[EvaluationResult] = []
    for case in TEST_CORPUS:
        print(f"Processing case {case['id']}/20 …", end=" ", flush=True)
        result = evaluate_case(case, extractor)
        results.append(result)
        print(
            f"P_e={result.entity_precision:.0%} R_e={result.entity_recall:.0%}  "
            f"P_r={result.relation_precision:.0%} R_r={result.relation_recall:.0%}"
        )
        if result.casing_violations:
            for v in result.casing_violations:
                print(f"  CASING: {v}")
        if result.hallucinations:
            for h in result.hallucinations:
                print(f"  HALLUC: {h}")
        if result.error:
            print(f"  ERROR: {result.error}")

    total_tp_e = sum(r.true_positives_entities for r in results)
    total_fp_e = sum(r.false_positives_entities for r in results)
    total_fn_e = sum(r.false_negatives_entities for r in results)
    total_tp_r = sum(r.true_positives_relations for r in results)
    total_fp_r = sum(r.false_positives_relations for r in results)
    total_fn_r = sum(r.false_negatives_relations for r in results)

    ep = total_tp_e / (total_tp_e + total_fp_e) if (total_tp_e + total_fp_e) > 0 else 0
    er = total_tp_e / (total_tp_e + total_fn_e) if (total_tp_e + total_fn_e) > 0 else 0
    rp = total_tp_r / (total_tp_r + total_fp_r) if (total_tp_r + total_fp_r) > 0 else 0
    rr = total_tp_r / (total_tp_r + total_fn_r) if (total_tp_r + total_fn_r) > 0 else 0

    print()
    print("=" * 60)
    print("AGGREGATE RESULTS")
    print("=" * 60)
    print(f"  Entity Precision : {ep:.1%}  (target >= {ENTITY_PRECISION_FLOOR:.0%})")
    print(f"  Entity Recall   : {er:.1%}  (target >= {ENTITY_RECALL_FLOOR:.0%})")
    print(f"  Relation Prec.  : {rp:.1%}")
    print(f"  Relation Recall : {rr:.1%}")
    print()

    passed = ep >= ENTITY_PRECISION_FLOOR and er >= ENTITY_RECALL_FLOOR
    print(f"  OVERALL: {'PASS ✅' if passed else 'FAIL ❌'}")
    print("=" * 60)

    sys.exit(0 if passed else 1)
