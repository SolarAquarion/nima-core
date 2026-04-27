from nima_core.storage.status_constants import ExtractionStatus, NERStatus


def test_extraction_status_values():
    assert ExtractionStatus.PENDING == "pending"
    assert ExtractionStatus.IN_PROGRESS == "in_progress"
    assert ExtractionStatus.DONE == "done"
    assert ExtractionStatus.ERROR == "error"


def test_ner_status_values():
    assert NERStatus.PENDING == "pending"
    assert NERStatus.IN_PROGRESS == "in_progress"
    assert NERStatus.ENRICHED == "enriched"
    assert NERStatus.ERROR == "error"


def test_ner_enriched_differs_from_extraction_done():
    # NERStatus.ENRICHED and ExtractionStatus.DONE are intentionally different strings.
    assert NERStatus.ENRICHED != ExtractionStatus.DONE
