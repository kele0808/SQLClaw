from datetime import timedelta

from text2sql.semantic.models import SemanticDefinitions
from text2sql.semantic.review import stale_reviews


def test_changed_filter_requires_new_review(defs: SemanticDefinitions) -> None:
    raw = defs.model_dump()
    metric = next(m for m in raw["metrics"] if m["name"] == "completed_work_order_count")
    metric["filters"][0]["value"] = 4
    assert stale_reviews(defs, SemanticDefinitions.model_validate(raw)) == [
        "metric:completed_work_order_count"
    ]
    metric["reviewed_at"] += timedelta(days=1)
    assert not stale_reviews(defs, SemanticDefinitions.model_validate(raw))
