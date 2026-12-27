from pathlib import Path

import pytest
import yaml

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.agent.records import QueryExecution
from text2sql.release.bundle import ReleaseBundle
from text2sql.semantic.models import ExampleDef


def _query() -> QueryExecution:
    inner = {
        "metrics": ["work_order_count"],
        "filters": [
            {"dimension": "customer", "op": "=", "values": [774411], "labels": ["secret-name"]},
            {"dimension": "work_order_status", "op": "=", "values": ["done"]},
        ],
        "assumptions": [{"type": "DEFAULT_FILTER", "value": "secret-note", "source": "test"}],
    }
    return QueryExecution(
        query_id="q_" + "1" * 32,
        datasource_id="demo",
        release_id=1,
        status="completed",
        question="统计工单量",
        plan_mode="IR",
        auto_execute=True,
        ir={**inner, "source": {"ir": inner, "link_dimension": "customer"}},
    )


def test_export_redacts_nested_filters_and_never_overwrites(
    bundle: ReleaseBundle, tmp_path: Path
) -> None:
    from text2sql.agent.examples import export_example

    query = _query()
    path = export_example(query, bundle, tmp_path, "owner")
    data = path.read_text()
    example = ExampleDef.model_validate(yaml.safe_load(data)["example"])
    assert path.parent == tmp_path / "examples" and path.stem == example.id
    assert (
        example.owner == "owner"
        and example.status == "DRAFT"
        and example.source_query_id == query.query_id
    )
    assert all(word not in data for word in ("secret", "774411", "assumptions"))
    for ir in [example.ir, example.ir["source"]["ir"]]:
        assert ir["filters"][0]["values"] == [] and ir["filters"][0]["labels"] == []
        assert ir["filters"][1]["values"] == ["done"]
    assert "774411" in str(query.ir)
    with pytest.raises(FileExistsError):
        export_example(query, bundle, tmp_path, "second")
    assert path.read_text() == data


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("plan_mode", "FALLBACK_SQL"),
        ("status", "failed"),
        ("datasource_id", "other"),
        ("auto_execute", False),
        ("release_id", 2),
        ("query_id", "../escape"),
    ],
)
def test_ineligible_query_never_writes(
    bundle: ReleaseBundle, tmp_path: Path, field: str, value: object
) -> None:
    from text2sql.agent.examples import export_example

    query = _query()
    setattr(query, field, value)
    with pytest.raises(ValueError):
        export_example(query, bundle, tmp_path, "owner")
    assert not list(tmp_path.iterdir())
