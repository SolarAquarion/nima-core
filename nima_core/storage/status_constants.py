"""Status machine constants for memory_nodes processing columns.

extraction_status lifecycle:  pending → in_progress → done | error
ner_status lifecycle:         pending → in_progress → enriched | error

Two distinct done-states ('done' vs 'enriched') reflect the fact that
extraction and NER are separate pipeline stages with separate ownership.
"""


class ExtractionStatus:
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    ERROR = "error"


class NERStatus:
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    ENRICHED = "enriched"
    ERROR = "error"
