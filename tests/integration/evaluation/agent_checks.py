"""Run the same selected IR through preview and execution on each fixture."""

from datetime import date
from uuid import uuid4

from sqlalchemy import select

from text2sql.agent.nodes.execute import execute_compiled
from text2sql.agent.nodes.plan import plan_with_repair
from text2sql.agent.repair import RepairBudget
from text2sql.agent.results import describe_result
from text2sql.db.system import session_scope
from text2sql.execution.gateway import CheckResult, ExecutionResult, Gateway
from text2sql.llm.providers.fake import FakeLLM
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, Compiled
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle
from text2sql.security.audit import QueryAudit
from text2sql.security.principals import Principal


def verify_compiled_execution(bundle: ReleaseBundle, gateway: Gateway) -> None:
    actor = Principal(1, "fixture", 1001, "analyst")
    ctx = CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 10)
    query_id = uuid4().hex
    provider = FakeLLM(
        {"repair_ir": ['{"metrics":["work_order_count"],"time_range":{"type":"ALL"}}']}
    )
    _, compiled = plan_with_repair(
        QueryIR(metrics=["unknown"]), ctx, "所有工单量", provider, RepairBudget()
    )
    assert isinstance(compiled, Compiled)
    check = execute_compiled(compiled, ctx, gateway, actor, query_id, auto_execute=False)
    assert isinstance(check, CheckResult)
    data = execute_compiled(compiled, ctx, gateway, actor, query_id, auto_execute=True)
    assert isinstance(data, ExecutionResult) and data.rows[0][0] > 0
    assert data.executed_sql == check.validated.sql
    report = describe_result(data, compiled.query, compiled.ir, bundle)
    assert "不限时间" in report.label
    assert report.lineage[0].metadata_release_id == bundle.release_id
    with session_scope() as session:
        events = session.scalars(
            select(QueryAudit).filter_by(query_id=query_id).order_by(QueryAudit.id)
        ).all()
        assert [(event.action, event.row_count) for event in events] == [
            ("CHECK", None),
            ("EXECUTE", 1),
        ]
        assert events[-1].id == data.audit_id
