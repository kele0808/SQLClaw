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
    from text2sql.sql.validator.ast_rules import AstLimits, parse_query
    from text2sql.sql.validator.objects import resolve_objects

    objects = resolve_objects(
        parse_query(sql, version, AstLimits()), ctx.bundle.snapshot, ctx.stale
    )
    assert objects.tables == outcome.query.tables
    from text2sql.sql.validator.fanout import validate_fanout
    from text2sql.sql.validator.joins import validate_joins

    evidence = validate_joins(objects.query, ctx.bundle.join_graph)
    validate_fanout(objects.query, evidence, ctx.bundle.snapshot)


def test_resolve_projected_objects_and_live_stale_marks(ctx: CompileContext) -> None:
    from text2sql.execution.errors import GatewayError
    from text2sql.sql.validator.ast_rules import AstLimits, parse_query
    from text2sql.sql.validator.objects import resolve_objects

    tree = parse_query(
        "WITH w AS (SELECT ID FROM t_work_order) SELECT w.id FROM w",
        ctx.bundle.db_version,
        AstLimits(),
    )
    result = resolve_objects(tree, ctx.bundle.snapshot, ctx.stale)
    assert result.tables == {"t_work_order"}
    assert result.columns == {"t_work_order.id"}
    with pytest.raises(GatewayError, match="STALE_OBJECT"):
        resolve_objects(
            tree, ctx.bundle.snapshot, StaleSet(frozenset({("COLUMN", "t_work_order.id")}))
        )
    unknown = parse_query("SELECT missing FROM t_work_order", ctx.bundle.db_version, AstLimits())
    with pytest.raises(GatewayError, match="UNKNOWN_COLUMN"):
        resolve_objects(unknown, ctx.bundle.snapshot, ctx.stale)
    unknown = parse_query("SELECT id FROM missing", ctx.bundle.db_version, AstLimits())
    with pytest.raises(GatewayError, match="UNKNOWN_TABLE"):
        resolve_objects(unknown, ctx.bundle.snapshot, ctx.stale)


def test_mysql_diagnostics_only_include_known_identifiers(ctx: CompileContext) -> None:
    from text2sql.execution.errors import classify_db_error, sanitize_db_error

    snap = ctx.bundle.snapshot
    assert classify_db_error(3024) == "TIMEOUT"
    assert (
        sanitize_db_error(1054, "Unknown column 'w.id' in 'field list'", snap)
        == "1054 DB_UNKNOWN_COLUMN id"
    )
    assert (
        sanitize_db_error(1054, "Unknown column 'private_value' in 'field list'", snap)
        == "1054 DB_UNKNOWN_COLUMN"
    )
    for errno in (1292, 1366):
        assert (
            sanitize_db_error(errno, "Incorrect value: 'id' and 'customer phone'", snap)
            == f"{errno} TYPE_ERROR"
        )


def test_verified_join_and_preaggregation(ctx: CompileContext) -> None:
    from text2sql.execution.errors import GatewayError
    from text2sql.sql.validator.ast_rules import AstLimits, parse_query
    from text2sql.sql.validator.joins import JoinEvidence, validate_joins
    from text2sql.sql.validator.objects import resolve_objects

    def check(sql: str) -> tuple[JoinEvidence, ...]:
        tree = parse_query(sql, ctx.bundle.db_version, AstLimits())
        objects = resolve_objects(tree, ctx.bundle.snapshot, ctx.stale)
        return validate_joins(objects.query, ctx.bundle.join_graph)

    evidence = check("SELECT w.id FROM t_work_order w JOIN t_work_process p ON p.work_id=w.id")
    assert evidence[0].step and evidence[0].step.fans_out
    evidence = check(
        "SELECT w.id FROM t_work_order w LEFT JOIN "
        "(SELECT work_id,SUM(duration) total FROM t_work_process GROUP BY work_id) p "
        "ON p.work_id=w.id"
    )
    assert evidence[0].aligned
    with pytest.raises(GatewayError, match="EDGE_NOT_VERIFIED"):
        check("SELECT w.id FROM t_work_order w JOIN t_employee e ON e.id=w.id")


@pytest.mark.parametrize(
    ("aggregate", "allowed"),
    [
        ("COUNT(w.id)", False),
        ("COUNT(DISTINCT w.id)", True),
        ("SUM(p.duration)", True),
        ("AVG(w.priority)", False),
        ("MAX(w.priority)", True),
    ],
)
def test_fanout_aggregate_grain(ctx: CompileContext, aggregate: str, allowed: bool) -> None:
    from text2sql.execution.errors import GatewayError
    from text2sql.sql.validator.ast_rules import AstLimits, parse_query
    from text2sql.sql.validator.fanout import validate_fanout
    from text2sql.sql.validator.joins import validate_joins
    from text2sql.sql.validator.objects import resolve_objects

    sql = f"SELECT {aggregate} FROM t_work_order w JOIN t_work_process p ON p.work_id=w.id"  # noqa: S608 - test fixture aggregate
    query = resolve_objects(
        parse_query(sql, ctx.bundle.db_version, AstLimits()), ctx.bundle.snapshot, ctx.stale
    ).query
    evidence = validate_joins(query, ctx.bundle.join_graph)
    if allowed:
        validate_fanout(query, evidence, ctx.bundle.snapshot)
    else:
        with pytest.raises(GatewayError, match="FANOUT_UNSAFE"):
            validate_fanout(query, evidence, ctx.bundle.snapshot)


@pytest.mark.parametrize(
    ("sql", "allowed"),
    [
        ("SELECT phone FROM t_employee", True),
        ("SELECT COUNT(DISTINCT phone) FROM t_employee", True),
        ("SELECT phone FROM t_employee GROUP BY phone", True),
        ("SELECT phone FROM t_employee ORDER BY phone", False),
        ('SELECT COUNT(*) FROM t_employee WHERE phone LIKE "138%"', False),
        ("SELECT MAX(phone) FROM t_employee", False),
    ],
)
def test_pii_viewer_constraints(ctx: CompileContext, sql: str, allowed: bool) -> None:
    from text2sql.execution.errors import GatewayError
    from text2sql.sql.validator.ast_rules import AstLimits, parse_query
    from text2sql.sql.validator.objects import resolve_objects
    from text2sql.sql.validator.permissions import validate_permissions

    query = resolve_objects(
        parse_query(sql, ctx.bundle.db_version, AstLimits()), ctx.bundle.snapshot, ctx.stale
    ).query
    if allowed:
        masks = validate_permissions(query, ctx.bundle.semantic, "pii_viewer")
        assert bool(masks) == ("COUNT" not in sql)
    else:
        with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
            validate_permissions(query, ctx.bundle.semantic, "pii_viewer")
    with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
        validate_permissions(query, ctx.bundle.semantic, "analyst")


def test_policy_pipeline_masks_and_bounds(ctx: CompileContext) -> None:
    from text2sql.core.config import get_settings
    from text2sql.security.principals import Principal
    from text2sql.sql.validator.pipeline import ExecutionRequest, validate_sql

    req = ExecutionRequest(
        "SELECT phone FROM t_employee",
        Principal(1, "test", 1001, "pii_viewer"),
        ctx.bundle,
        ctx.stale,
        "IR",
        "fixture",
        10,
    )
    result = validate_sql(req, get_settings())
    assert result.pii_projections == {0: ("t_employee.phone", "PHONE")}
    assert result.sql.endswith("LIMIT 11")


def test_cost_binds_only_base_sources(ctx: CompileContext) -> None:
    from text2sql.core.config import get_settings
    from text2sql.execution.cost_checker import tenant_plan_sql
    from text2sql.security.principals import Principal
    from text2sql.sql.validator.pipeline import ExecutionRequest, validate_sql

    req = ExecutionRequest(
        "WITH w AS (SELECT id FROM t_work_order) SELECT id FROM w",
        Principal(1, "fixture", 1001, "analyst"),
        ctx.bundle,
        ctx.stale,
        "IR",
        "fixture",
        10,
    )
    validated = validate_sql(req, get_settings())
    sql = tenant_plan_sql(validated, req, "t2s_t1001")
    assert sql.startswith("EXPLAIN FORMAT=JSON ")
    from sqlglot import exp, parse_one

    tree = parse_one(sql.removeprefix("EXPLAIN FORMAT=JSON "), read="mysql")
    assert {(t.name, t.db) for t in tree.find_all(exp.Table)} == {
        ("t_work_order", "t2s_t1001"),
        ("w", ""),
    }


def test_cost_connection_configuration_fails_closed(ctx: CompileContext) -> None:
    from pydantic import SecretStr

    from text2sql.core.config import get_settings
    from text2sql.execution.cost_checker import CostChecker
    from text2sql.execution.errors import GatewayError

    settings = get_settings().model_copy(deep=True)
    settings.tenant_db_urls = {
        "1001": SecretStr("mysql+pymysql://t2s_t1001:local@localhost:3306/t2s_t1001")
    }
    for url in (
        None,
        "mysql+pymysql://cost:local@otherhost:3306/t2s_business",
        "mysql+pymysql://t2s_t1001:local@localhost:3306/t2s_business",
    ):
        settings.explain_db_url = SecretStr(url) if url else None
        checker = CostChecker(settings)
        with pytest.raises(GatewayError, match="TENANT_NOT_CONFIGURED"):
            checker._pool(1001)


def test_default_range_survives_replanning_without_trusting_old_text(ctx: CompileContext) -> None:
    first = plan_query(QueryIR(metrics=["work_order_count"]), ctx)
    assert isinstance(first, Planned)
    again = plan_query(first.ir, ctx)
    assert isinstance(again, Planned)
    assert [a.type for a in again.ir.assumptions] == [a.type for a in first.ir.assumptions]
