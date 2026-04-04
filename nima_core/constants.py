"""NIMA Core Constants - defined once, used everywhere."""

# Memory scoring
DEFAULT_LEARNING_RATE = 0.1
MIN_MEMORY_AGE_HOURS = 3.0
MAX_MEMORY_AGE_DAYS = 30.0

# Affect dimensions (Panksepp's 7 primary affects)
AFFECT_DIMENSIONS = 7

# Embeddings
DEFAULT_EMBEDDING_DIM = 768
HYPERBOLIC_CURVATURE = 1.0

# Memory blocks
DEFAULT_BLOCK_SIZE = 1000
MAX_BLOCKS = 10000

# NER ontology
NIMA_ONTOLOGY = {
    "entity_types": [
        {
            "name": "Person",
            "description": "A human such as a user, family member, or colleague.",
            "attributes": ["role", "relationship"],
        },
        {
            "name": "Agent",
            "description": "An AI agent or bot identity.",
            "attributes": ["role", "capability", "workspace"],
        },
        {
            "name": "Project",
            "description": "A software project, codebase, or system.",
            "attributes": ["status", "language", "location"],
        },
        {
            "name": "Concept",
            "description": "An idea, topic, or domain concept.",
            "attributes": ["domain", "related_to"],
        },
        {
            "name": "Emotion",
            "description": "An emotional state or affective experience.",
            "attributes": ["valence", "intensity"],
        },
        {
            "name": "Event",
            "description": "A specific occurrence or milestone.",
            "attributes": ["date", "participants", "outcome"],
        },
    ],
    "relation_types": [
        {"name": "TRUSTS"},
        {"name": "BUILT_BY"},
        {"name": "KNOWS_ABOUT"},
        {"name": "FELT"},
        {"name": "WORKS_ON"},
        {"name": "REPORTS_TO"},
        {"name": "PARTICIPATED_IN"},
        {"name": "RELATED_TO"},
    ],
}
