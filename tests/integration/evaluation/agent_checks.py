"""Run the same selected IR through preview and execution on each fixture."""

from datetime import UTC, date, datetime
from time import monotonic

from sqlalchemy import select

from text2sql.agent.nodes.execute import execute_compiled
from text2sql.agent.nodes.plan import plan_with_repair
from text2sql.agent.records import QueryTraceEvent
from text2sql.agent.repair import RepairBudget
from text2sql.agent.results import describe_result
from text2sql.agent.store import begin_query, complete_query, lock_running_query, record_node
from text2sql.db.system import session_scope
from text2sql.execution.gateway import CheckResult, ExecutionResult, Gateway
from text2sql.llm.providers.fake import FakeLLM
from text2sql.metadata.stale import StaleSet
from text2sql.observability.trace_context import new_trace_id, reset_trace_id, set_trace_id
from text2sql.planner.context import CompileContext, Compiled
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle
from text2sql.security.audit import QueryAudit
from text2sql.security.principals import Principal


def verify_compiled_execution(bundle: ReleaseBundle, gateway: Gateway) -> None:
    trace_id = new_trace_id()
    token = set_trace_id(trace_id)
    try:
        _verify_query(bundle, gateway, trace_id)
    finally:
        reset_trace_id(token)


def _verify_query(bundle: ReleaseBundle, gateway: Gateway, trace_id: str) -> None:
    actor = Principal(1, "fixture", 1001, "analyst")
    ctx = CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 10)
    started = monotonic()
    with session_scope() as session:
        query_id = begin_query(
            session,
            actor,
            bundle.datasource_id,
            bundle.release_id,
            "所有工单量",
            ctx.as_of,
            trace_id,
            auto_execute=True,
        ).query_id
    plan_start = datetime.now(UTC)
    budget = RepairBudget()
    provider = FakeLLM(
        {"repair_ir": ['{"metrics":["work_order_count"],"time_range":{"type":"ALL"}}']}
    )
    _, compiled = plan_with_repair(
        QueryIR(metrics=["unknown"]), ctx, "所有工单量", provider, budget
    )
    assert isinstance(compiled, Compiled)
    with session_scope() as session:
        query = lock_running_query(session, query_id)
        assert query
        record_node(
            session,
            query,
            "repair",
            plan_start,
            round((monotonic() - started) * 1000),
            attempts=provider.budget.attempts,
            model=provider.model,
            repair_category=budget.categories[0],
        )
    check = execute_compiled(compiled, ctx, gateway, actor, query_id, auto_execute=False)
    assert isinstance(check, CheckResult)
    data = execute_compiled(compiled, ctx, gateway, actor, query_id, auto_execute=True)
    assert isinstance(data, ExecutionResult) and data.rows[0][0] > 0
    assert data.executed_sql == check.validated.sql
    report = describe_result(data, compiled.query, compiled.ir, bundle)
    assert "不限时间" in report.label
    assert report.lineage[0].metadata_release_id == bundle.release_id
    with session_scope() as session:
        query = lock_running_query(session, query_id)
        assert query and query.llm_calls == query.repair_count == 1
        complete_query(
            query, compiled.ir, data, report, elapsed_ms=round((monotonic() - started) * 1000)
        )
        event = session.scalars(select(QueryTraceEvent).filter_by(query_id=query_id)).one()
        assert (
            event.trace_id == trace_id
            and event.started_at == provider.budget.attempts[0].started_at
        )
        events = session.scalars(
            select(QueryAudit).filter_by(query_id=query_id).order_by(QueryAudit.id)
        ).all()
        assert [(event.action, event.row_count) for event in events] == [
            ("CHECK", None),
            ("EXECUTE", 1),
        ]
        assert all(row.trace_id == trace_id for row in events)
        assert events[-1].id == data.audit_id
