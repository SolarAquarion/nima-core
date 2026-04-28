"""NIMA's domain-specific ontology for entity and relation extraction."""

VERSION = "1.0"

NIMA_ONTOLOGY = {
    "entity_types": [
        {
            "name": "Person",
            "description": "Individual human — family members, friends, colleagues",
            "attributes": ["relationship_to_nova", "role"],
        },
        {
            "name": "Agent",
            "description": "AI agent or bot — NIMA, Nova, Celeste, sub-agents, hive members. Includes named AI systems.",
            "attributes": ["agent_type", "capabilities"],
        },
        {
            "name": "Project",
            "description": "Named initiative, codebase, or product — NIMA, MiroFish, Hive-Mind, emjac, etc.",
            "attributes": ["status", "domain"],
        },
        {
            "name": "Concept",
            "description": "Abstract technical or philosophical idea — VSA, memory consolidation, Hebbian learning, attention",
            "attributes": ["domain"],
        },
        {
            "name": "Emotion",
            "description": "Affective state — excitement, frustration, pride, curiosity, grief",
            "attributes": ["valence", "intensity"],
        },
        {
            "name": "Event",
            "description": "Discrete occurrence — a conversation, deployment, meeting, dream cycle, incident",
            "attributes": ["timestamp", "outcome"],
        },
        {
            "name": "Technology",
            "description": "Programming language, framework, database, or tool — Python, Postgres, Redis, React, Docker, etc.",
            "attributes": ["category", "purpose"],
        },
        {
            "name": "Location",
            "description": "Geographic place — city, state, country, or workspace — Austin, New York, home office, church",
            "attributes": ["type", "relevance"],
        },
        {
            "name": "Religion",
            "description": "Religious affiliation, tradition, or spiritual practice — Orthodox Christian, Catholic, Buddhist, etc.",
            "attributes": ["tradition", "practice_level"],
        },
        {
            "name": "Organization",
            "description": "Company, university, research lab, or institution — Anthropic, MIT, Stanford, DeepMind, OpenAI",
            "attributes": ["type", "domain"],
        },
    ],
    "relation_types": [
        {
            "name": "KNOWS",
            "description": "Personal or social relationship between two people or agents",
            "source_targets": [
                {"source": "Person", "target": "Person"},
                {"source": "Agent", "target": "Person"},
            ],
        },
        {
            "name": "WORKS_ON",
            "description": "Active involvement in a project or initiative",
            "source_targets": [
                {"source": "Person", "target": "Project"},
                {"source": "Agent", "target": "Project"},
            ],
        },
        {
            "name": "PART_OF",
            "description": "Hierarchical membership — agent belongs to a system, project is part of larger effort",
            "source_targets": [
                {"source": "Agent", "target": "Project"},
                {"source": "Project", "target": "Project"},
            ],
        },
        {
            "name": "DISCUSSES",
            "description": "Conversation or attention directed at a concept or project",
            "source_targets": [
                {"source": "Person", "target": "Concept"},
                {"source": "Agent", "target": "Concept"},
                {"source": "Person", "target": "Project"},
            ],
        },
        {
            "name": "TRIGGERED",
            "description": "An event or situation that caused an emotional state",
            "source_targets": [
                {"source": "Event", "target": "Emotion"},
                {"source": "Project", "target": "Emotion"},
            ],
        },
        {
            "name": "EXPERIENCED",
            "description": "A person or agent participated in or witnessed an event",
            "source_targets": [
                {"source": "Person", "target": "Event"},
                {"source": "Agent", "target": "Event"},
            ],
        },
        {
            "name": "COLLABORATED_WITH",
            "description": "Two agents or people worked together on something",
            "source_targets": [
                {"source": "Person", "target": "Person"},
                {"source": "Agent", "target": "Agent"},
                {"source": "Person", "target": "Agent"},
            ],
        },
        {
            "name": "RELATED_TO",
            "description": "Generic conceptual association — fallback when no specific relation fits",
            "source_targets": [{"source": "Concept", "target": "Concept"}],
        },
        {
            "name": "FEATURES",
            "description": "Technology or tool used in a project — Python, Postgres, Redis, React, Docker",
            "source_targets": [
                {"source": "Project", "target": "Technology"},
                {"source": "Agent", "target": "Technology"},
            ],
        },
        {
            "name": "AFFILIATED_WITH",
            "description": "Religious or spiritual affiliation",
            "source_targets": [
                {"source": "Person", "target": "Religion"},
            ],
        },
        {
            "name": "LOCATED_AT",
            "description": "Physical or virtual location",
            "source_targets": [
                {"source": "Person", "target": "Location"},
                {"source": "Agent", "target": "Location"},
            ],
        },
    ],
}
