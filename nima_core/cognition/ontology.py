"""NIMA's domain-specific ontology for entity and relation extraction.

This ontology combines:
1. Domain types (Agent, Project, Concept, Emotion, Event) - NIMA-specific
2. Standard NER types (Person, Organization, Location) - for cross-linking with episodic memory
"""

VERSION = "2.0"

# Standard NER entity types - extracted from memory text for cross-linking
NER_ENTITY_TYPES = [
    {
        "name": "Person",
        "description": "Individual human — family members, friends, colleagues, people mentioned in memory",
        "attributes": ["relationship_to_nima", "role", "first_seen"],
    },
    {
        "name": "Organization",
        "description": "Company, team, or group — corporations, open source projects, institutions",
        "attributes": ["type", "domain"],
    },
    {
        "name": "Location",
        "description": "Geographic location — cities, countries, venues, virtual spaces",
        "attributes": ["type", "region"],
    },
]

# NIMA domain entity types - system-specific concepts
DOMAIN_ENTITY_TYPES = [
    {
        "name": "Agent",
        "description": "AI agent or bot — NIMA, Nova, Celeste, sub-agents, hive members",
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
]

# All entity types combined
ALL_ENTITY_TYPES = NER_ENTITY_TYPES + DOMAIN_ENTITY_TYPES

NIMA_ONTOLOGY = {
    "entity_types": ALL_ENTITY_TYPES,
    "ner_entity_types": NER_ENTITY_TYPES,
    "domain_entity_types": DOMAIN_ENTITY_TYPES,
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
        # New relation types for NER entity cross-linking
        {
            "name": "AFFILIATED_WITH",
            "description": "Person belongs to or works for an organization",
            "source_targets": [
                {"source": "Person", "target": "Organization"},
            ],
        },
        {
            "name": "LOCATED_AT",
            "description": "Person or Organization is located in a location",
            "source_targets": [
                {"source": "Person", "target": "Location"},
                {"source": "Organization", "target": "Location"},
            ],
        },
        {
            "name": "MEMBER_OF",
            "description": "Person is a member of an organization or group",
            "source_targets": [
                {"source": "Person", "target": "Organization"},
            ],
        },
    ],
}
