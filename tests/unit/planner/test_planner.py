from datetime import date

import pytest

from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.graph.models import JoinGraph
from text2sql.metadata.snapshot import SchemaSnapshot
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, PlanFailed, Planned
from text2sql.planner.planner import plan_query
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle
from text2sql.semantic.loader import build_semantic_model
from text2sql.semantic.models import SemanticDefinitions


@pytest.fixture
def ctx(snapshot: SchemaSnapshot, graph: JoinGraph, defs: SemanticDefinitions) -> CompileContext:
    model = build_semantic_model(defs, snapshot, graph)
    bundle = ReleaseBundle(1, "demo", snapshot, graph, model, "mysql", (8, 0, 46))
    return CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 1000)


@pytest.mark.parametrize(
    ("fragment", "code"),
    [
        ({"dimensions": ["employee"]}, "AMBIGUOUS_JOIN_ROLE"),
        ({"metrics": ["avg_process_duration"], "dimensions": ["tag"]}, "FANOUT_UNSAFE"),
        (
            {"filters": [{"column": "t_work_order.tenant_id", "op": "=", "values": [1]}]},
            "TENANT_KEY_FORBIDDEN",
        ),
        (
            {"filters": [{"dimension": "work_order_status", "op": "=", "values": ["未知"]}]},
            "UNKNOWN_ENUM_VALUE",
        ),
    ],
)
def test_unsafe_or_ambiguous_binding(
    ctx: CompileContext, fragment: dict[str, object], code: str
) -> None:
    outcome = plan_query(QueryIR.model_validate({"metrics": ["work_order_count"]} | fragment), ctx)
    assert isinstance(outcome, PlanFailed)
    assert code in {error.code for error in outcome.errors}


def test_department_and_status(ctx: CompileContext) -> None:
    ir = QueryIR.model_validate(
        {
            "metrics": ["work_order_count"],
            "dimensions": ["department"],
            "filters": [{"dimension": "work_order_status", "op": "=", "values": ["已解决"]}],
        }
    )
    result = plan_query(ir, ctx)
    assert isinstance(result, Planned)
    (block,) = result.plan.blocks
    assert block.dimensions[0].role == "HANDLER_DEPARTMENT"
    assert block.filters[0].values == (3,)
    assert block.window and block.window[0].date() == date(2026, 6, 1)
    assert "DEFAULT_JOIN_ROLE" in {a.type for a in result.ir.assumptions}
    assert not ir.assumptions


def test_compiler_caches_without_sharing_mutable_ir(ctx: CompileContext) -> None:
    from text2sql.planner.context import Compiled
    from text2sql.sql.generator.compiler import compile_ir

    ir = QueryIR.model_validate(
        {"metrics": ["work_order_count", "avg_process_duration"], "dimensions": ["department"]}
    )
    result = compile_ir(ir, ctx)
    assert isinstance(result, Compiled)
    assert set(result.query.edges_used) == {
        "employee_department",
        "process_work_order",
        "work_order_handler",
    }
    assert "SUM(" in result.query.sql
    assert {item.metric for item in result.query.lineage} == {
        "work_order_count",
        "avg_process_duration",
    }
    result.ir.metrics.clear()
    hit = compile_ir(ir, ctx)
    assert isinstance(hit, Compiled) and len(hit.ir.metrics) == 2


@pytest.mark.parametrize("target", ["mysql57", "mysql80"])
@pytest.mark.parametrize("case", [8, 17, 23, 29, 34])
def test_sql_snapshot(
    ctx: CompileContext, target: str, case: int, pytestconfig: pytest.Config
) -> None:
    from dataclasses import replace
    from pathlib import Path

    import yaml
    from sqlglot import parse_one

    from text2sql.planner.context import Compiled
    from text2sql.sql.generator.compiler import compile_ir

    root = Path(__file__).resolve().parents[3]
    path = root / "benchmarks/acceptance/questions" / f"acc_{case:03}.yaml"
    ir = QueryIR.model_validate(yaml.safe_load(path.read_text())["expected_ir"])
    version = (5, 7, 44) if target == "mysql57" else (8, 0, 46)
    outcome = compile_ir(ir, replace(ctx, bundle=replace(ctx.bundle, db_version=version)))
    assert isinstance(outcome, Compiled)
    sql = parse_one(outcome.query.sql, read="mysql").sql(dialect="mysql", pretty=True) + "\n"
    snapshot = root / "tests/unit/sql/snapshots" / f"acc_{case:03}.{target}.sql"
    if pytestconfig.getoption("--update-snapshots"):
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_text(sql)
    assert snapshot.read_text() == sql
