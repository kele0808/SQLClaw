from typing import Any

import pytest

from text2sql.graph.models import JoinGraph
from text2sql.metadata.snapshot import SchemaSnapshot
from text2sql.metadata.stale import StaleSet
from text2sql.semantic.loader import build_semantic_model
from text2sql.semantic.models import ExampleDef, SemanticDefinitions, SemanticLoadError


def test_contract(defs: SemanticDefinitions, snapshot: SchemaSnapshot, graph: JoinGraph) -> None:
    model = build_semantic_model(defs, snapshot, graph)
    assert len(model.metrics()) == 11 and len(model.dimensions()) == 10
    assert model.default_join_path("employee", "t_work_order") is None
    path = model.default_join_path("department", "t_work_order")
    assert path and path.role == "HANDLER_DEPARTMENT"
    assert model.anchor_table("avg_process_duration") == "t_work_order"
    assert model.domain_of_table("t_work_order") == ("work_order",)
    assert model.metric("work_order_count").domain == "work_order"
    deps = model.dependencies()
    assert {
        ("COLUMN", "t_work_process.duration"),
        ("EDGE", "process_work_order"),
        ("COLUMN", "t_work_order.create_time"),
    } <= deps["METRIC", "avg_process_duration"]
    assert ("EDGE", "work_order_handler") in deps["DIMENSION", "department"]
    assert "t_employee.email" in model.value_index_args()[1]


@pytest.mark.parametrize(
    ("code", "name", "field", "value"),
    [
        ("UNKNOWN_TABLE", "work_order_count", "expression.table", "absent"),
        ("UNKNOWN_COLUMN", "work_order_count", "expression.column", "absent"),
        ("DEPRECATED_COLUMN_USED", "work_order_count", "expression.column", "legacy_status"),
        ("SENSITIVE_COLUMN_USED", "employee", "source.column", "phone"),
        ("TENANT_KEY_USED", "employee", "source.key_column", "tenant_id"),
        ("UNKNOWN_EDGE", "avg_process_duration", "expression.per.via_edge", "absent"),
        ("PATH_BROKEN", "avg_process_duration", "expression.per.via_edge", "employee_department"),
        ("FANOUT_NOT_DECLARED", "tag", "allows_fanout", False),
        ("MULTIPLE_DEFAULT_PATHS", "department", "join_paths.1.default", True),
        ("TIME_FIELD_UNREACHABLE", "work_order_count", "time_dimension.column", "id"),
        ("AGGREGATION_TYPE", "avg_process_duration", "expression.column", "action"),
        ("RATIO_COMPONENT", "work_order_completion_rate", "numerator", "absent"),
        (
            "RATIO_TIME_MISMATCH",
            "work_order_completion_rate",
            "numerator",
            "completed_work_order_count",
        ),
        ("VERIFIED_DEPENDS_ON_UNVERIFIED", "work_order_count", "status", "DRAFT"),
        ("REVIEW_INCOMPLETE", "work_order_count", "reviewer", "demo-definer"),
        ("UNKNOWN_DOMAIN", "work_order_count", "domain", "absent"),
    ],
)
def test_bad_reference(
    defs: SemanticDefinitions,
    snapshot: SchemaSnapshot,
    graph: JoinGraph,
    code: str,
    name: str,
    field: str,
    value: Any,
) -> None:
    raw = defs.model_dump(mode="json")
    obj = next(x for x in raw["metrics"] + raw["dimensions"] if x["name"] == name)
    *parents, key = field.split(".")
    for part in parents:
        obj = obj[int(part) if part.isdecimal() else part]
    obj[key] = value
    with pytest.raises(SemanticLoadError) as error:
        build_semantic_model(SemanticDefinitions.model_validate(raw), snapshot, graph)
    assert code in {i.code for i in error.value.issues}


@pytest.mark.parametrize(
    ("column", "annotation", "code"),
    [
        ("t_employee.tenant_id", {}, "TENANT_KEY_MISSING"),
        (
            "t_employee.email",
            dict(sensitivity="PII", masking="EMAIL", value_index=True),
            "VALUE_INDEX_SENSITIVE",
        ),
        ("t_employee.tenant_id", dict(role="tenant_key", values=["a"]), "VALUE_INDEX_SENSITIVE"),
        ("t_employee.id", dict(values=["a"]), "DECLARED_VALUES_INVALID"),
        ("t_work_order.channel", dict(values=["web"]), "DECLARED_VALUES_INVALID"),
        (
            "t_customer.customer_name",
            dict(values=["a"], value_index=False),
            "DECLARED_VALUES_INVALID",
        ),
        ("t_customer.customer_name", dict(values=["a", "a"]), "DECLARED_VALUES_INVALID"),
    ],
)
def test_column_policy(
    defs: SemanticDefinitions,
    snapshot: SchemaSnapshot,
    graph: JoinGraph,
    column: str,
    annotation: dict[str, Any],
    code: str,
) -> None:
    raw = defs.model_dump()
    raw["columns"][column] = annotation
    with pytest.raises(SemanticLoadError) as error:
        build_semantic_model(SemanticDefinitions.model_validate(raw), snapshot, graph)
    assert code in {i.code for i in error.value.issues}


def test_terms_and_enums(
    defs: SemanticDefinitions, snapshot: SchemaSnapshot, graph: JoinGraph
) -> None:
    raw = defs.model_dump(mode="json")
    raw["enums"][0]["values"][0]["code"] = (
        "wrong" if isinstance(raw["enums"][0]["values"][0]["code"], int) else 1
    )
    raw["terms"][0]["default"] = "unknown"
    with pytest.raises(SemanticLoadError) as error:
        build_semantic_model(SemanticDefinitions.model_validate(raw), snapshot, graph)
    assert {"ENUM_CODE_TYPE", "TERM_REF"} <= {i.code for i in error.value.issues}


def example(**ir: Any) -> ExampleDef:
    return ExampleDef.model_validate(
        dict(
            id="ex_demo",
            question="演示问题",
            owner="dev",
            reviewer="qa",
            reviewed_at="2026-12-01",
            status="VERIFIED",
            ir=ir,
        )
    )


@pytest.mark.parametrize(
    ("code", "ir"),
    [
        ("EXAMPLE_REF", dict(metrics=["unknown"])),
        ("EXAMPLE_REF", dict(top_n={"partition_by": ["unknown"]})),
        ("EXAMPLE_ENTITY_VALUE", dict(filters=[dict(dimension="employee", values=[42])])),
        ("EXAMPLE_TENANT_KEY", dict(filters=[dict(column="t_work_order.tenant_id")])),
    ],
)
def test_bad_example(
    defs: SemanticDefinitions,
    snapshot: SchemaSnapshot,
    graph: JoinGraph,
    code: str,
    ir: dict[str, Any],
) -> None:
    with pytest.raises(SemanticLoadError) as error:
        build_semantic_model(
            defs.model_copy(update={"examples": (example(**ir),) * 2}), snapshot, graph
        )
    assert {code, "EXAMPLE_ID"} <= {i.code for i in error.value.issues}


def test_live_dependencies(
    defs: SemanticDefinitions, snapshot: SchemaSnapshot, graph: JoinGraph
) -> None:
    ex = example(metrics=["work_order_count"], dimensions=["department"])
    simple = example(metrics=["customer_count"]).model_copy(update={"id": "ex_other"})
    defs = defs.model_copy(update={"examples": (ex, simple)})
    model = build_semantic_model(defs, snapshot, graph)
    assert model.examples() == (ex, simple)
    assert model.examples(StaleSet(frozenset({("EDGE", "work_order_handler")}))) == (simple,)
    metrics = tuple(
        m if m.name != "customer_count" else m.model_copy(update={"status": "DEPRECATED"})
        for m in defs.metrics
    )
    assert build_semantic_model(
        defs.model_copy(update={"metrics": metrics}), snapshot, graph
    ).examples() == (ex,)


def test_reverse_preaggregation_rejected(
    defs: SemanticDefinitions, snapshot: SchemaSnapshot, graph: JoinGraph
) -> None:
    raw = defs.model_dump(mode="json")
    expr = next(m["expression"] for m in raw["metrics"] if m["name"] == "avg_process_duration")
    expr.update(table="t_work_order", column="id")
    expr["per"]["table"] = "t_work_process"
    with pytest.raises(SemanticLoadError) as error:
        build_semantic_model(SemanticDefinitions.model_validate(raw), snapshot, graph)
    assert "PER_EDGE_FANS_OUT" in {i.code for i in error.value.issues}
