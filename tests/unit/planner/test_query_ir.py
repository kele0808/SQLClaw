from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from text2sql.planner.ir_edit import IREditError, IREditOp, apply_edits
from text2sql.planner.query_ir import QueryIR, canonical_ir_hash


@pytest.mark.parametrize("name", ["industry", "industry_yoy"])
def test_architecture_samples(name: str) -> None:
    path = Path(__file__).resolve().parents[2] / "fixtures/ir" / f"{name}.json"
    ir = QueryIR.model_validate_json(path.read_text())
    assert ir.dimensions[0].id == "industry"
    assert QueryIR.model_validate_json(ir.model_dump_json()) == ir
    assert QueryIR.model_json_schema()["$defs"]["QueryIR"]["additionalProperties"] is False


@pytest.mark.parametrize(
    "extra",
    [
        {"sql": "select 1"},
        {"dimensions": [{"id": "customer", "sql": "abc"}]},
        {"filters": [{"op": "=", "column": "a", "dimension": "b"}]},
        {"dimensions": ["time"]},
        {"time_offsets": [{"name": "x;", "unit": "DAY", "value": 1}]},
        {"time_range": {"type": "RELATIVE", "unit": "DAY", "value": 0}},
        {"top_n": {"n": 101, "by": "count"}},
    ],
)
def test_reject_invalid_input(extra: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        QueryIR.model_validate({"metrics": ["count"], **extra})


def test_hash_is_structural_and_recursive() -> None:
    raw = dict(
        metrics=["aa", "bb"],
        dimensions=["city", "employee"],
        filters=[
            dict(dimension="city", op="=", values=["A"]),
            dict(column="t.id", op="=", values=[3]),
        ],
        sort=[dict(by="aa"), dict(by="bb")],
    )
    ir = QueryIR.model_validate(raw)
    altered = ir.model_dump()
    for key in ("metrics", "dimensions", "filters"):
        altered[key].reverse()
    altered["filters"][0]["labels"] = ["label"]
    altered["clarification"] = {"message": "question"}
    altered["assumptions"] = [dict(type="DEFAULT_FILTER", source="x", value="v")]

    def digest() -> str:
        return canonical_ir_hash(QueryIR.model_validate(altered))

    expected = canonical_ir_hash(ir)
    assert digest() == expected
    altered["sort"].reverse()
    assert digest() != expected
    altered["sort"].reverse()
    altered["dimensions"][0]["join_role"] = "WORK_ORDER_HANDLER"
    assert digest() != expected
    altered["dimensions"][0]["join_role"] = None
    altered["filters"][0]["values"] = [4]
    assert digest() != expected
    assert ir == QueryIR.model_validate(raw)


def test_edits_preserve_input_and_update_both_roles() -> None:
    adapter = TypeAdapter(list[IREditOp])
    original = QueryIR.model_validate(
        dict(metrics=["aa"], dimensions=["city"], clarification={"x": 1})
    )
    ops = adapter.validate_python(
        [
            dict(op="set_time_field", time_field="t.created"),
            dict(op="add_dimension", dimension=dict(id="employee")),
            dict(op="add_filter", filter=dict(dimension="employee", op="=", values=[3])),
            dict(op="set_join_role", dimension="employee", join_role="HANDLER"),
            dict(op="set_metrics", metrics=["bb"]),
            dict(op="set_sort", sort=[dict(by="bb")]),
            dict(op="set_limit", limit=15),
            dict(op="set_top_n", top_n=dict(n=3, by="bb")),
            dict(op="remove_dimension", id="city"),
        ]
    )
    edited = apply_edits(original, ops)
    assert edited.time_range and edited.time_range.time_field == "t.created"
    assert edited.dimensions[0].join_role == edited.filters[0].join_role == "HANDLER"
    assert edited.top_n and edited.limit == 15 and edited.sort[0].by == "bb"
    assert edited.clarification is None and original.clarification
    assert original.metrics == ["aa"] and edited.metrics == ["bb"]
    remove = adapter.validate_python(
        [
            dict(op="remove_filter", target="employee"),
            dict(op="set_time_range", time_range=dict(type="ALL")),
            dict(op="set_top_n", top_n=None),
        ]
    )
    final = apply_edits(edited, remove)
    assert (
        not final.filters
        and final.time_range
        and final.time_range.type == "ALL"
        and not final.top_n
    )
    with pytest.raises(IREditError, match="employee"):
        apply_edits(final, remove)


def test_all_expressible_drafts_have_ir() -> None:
    import yaml

    directory = Path(__file__).resolve().parents[3] / "benchmarks/acceptance/questions"
    cases = [yaml.safe_load(p.read_text()) for p in sorted(directory.glob("*.yaml"))]
    expressible = [case for case in cases if case.get("ir_expressibility") == "EXPRESSIBLE"]
    assert len(expressible) == 43
    for case in expressible:
        assert QueryIR.model_validate(case["expected_ir"]).metrics
