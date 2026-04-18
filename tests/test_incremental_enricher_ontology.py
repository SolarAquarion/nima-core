"""Regression: IncrementalEnricher must pass ontology to NERExtractor.extract().

Prior bug: incremental_enrichment.py called `ner_extractor.extract(text)` without
the required `ontology` argument, causing every new-memory ingestion after the
Apr-16 switch to fail with "missing 1 required positional argument: 'ontology'".
All 315 post-fix NER attempts errored silently; the pipeline produced zero new
entities or relations.
"""

from __future__ import annotations

import os
import tempfile
from unittest.mock import MagicMock


def test_extract_is_called_with_ontology():
    fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)

    try:
        from nima_core.cognition.ontology import NIMA_ONTOLOGY
        from nima_core.storage.incremental_enrichment import IncrementalEnricher

        fake_extractor = MagicMock()
        fake_extractor.extract.return_value = {"entities": [], "relations": []}

        enricher = IncrementalEnricher(
            db_path=tmp_path,
            ner_extractor=fake_extractor,
        )
        enricher.process_memory(memory_id=1, text="Alice met Bob in Paris.")

        assert fake_extractor.extract.call_count == 1
        args, kwargs = fake_extractor.extract.call_args
        passed_ontology = args[1] if len(args) > 1 else kwargs.get("ontology")

        assert passed_ontology is NIMA_ONTOLOGY, (
            "IncrementalEnricher must forward NIMA_ONTOLOGY to NERExtractor.extract; "
            f"got {type(passed_ontology).__name__}"
        )
    finally:
        os.unlink(tmp_path)


def test_extract_signature_matches_call_site():
    """Belt-and-suspenders: catch future signature drift."""
    import inspect

    from nima_core.cognition.ner_extractor import NERExtractor

    sig = inspect.signature(NERExtractor.extract)
    required = [
        name for name, p in sig.parameters.items()
        if p.default is inspect.Parameter.empty and name != "self"
    ]
    assert required == ["text", "ontology"], (
        f"NERExtractor.extract signature changed: required params are {required}. "
        f"Update IncrementalEnricher._process_memory to match."
    )
