"""Run the same selected IR through preview and execution on each fixture."""

from datetime import UTC, date, datetime
from pathlib import Path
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


def verify_compiled_execution(bundle: ReleaseBundle, gateway: Gateway, actor: Principal) -> None:
    trace_id = new_trace_id()
    token = set_trace_id(trace_id)
    try:
        _verify_query(bundle, gateway, trace_id, actor)
    finally:
        reset_trace_id(token)


def _verify_query(bundle: ReleaseBundle, gateway: Gateway, trace_id: str, actor: Principal) -> None:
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
    _verify_service(bundle, actor, trace_id, data.rows)


def _verify_service(
    bundle: ReleaseBundle, actor: Principal, trace_id: str, expected: tuple[tuple[object, ...], ...]
) -> None:
    from unittest.mock import patch

    from text2sql.agent.service import QueryOptions, QueryRequest, run_query

    provider = FakeLLM(
        {
            "understand": [
                '{"intent":"ANALYTICAL_QUERY","ir":{"metrics":["work_order_count"],"time_range":{"type":"ALL"}}}'
            ]
        }
    )
    request = QueryRequest(
        datasource_id=bundle.datasource_id,
        question="所有工单量",
        options=QueryOptions(explain_sql=False, max_rows=10),
    )
    with patch("text2sql.agent.service.get_llm_provider", return_value=provider):
        response = run_query(request, actor, release_id=bundle.release_id, as_of=date(2026, 6, 30))
    assert response.status == "completed", response.error
    assert response.data == [list(row) for row in expected]
    assert response.trace_id == trace_id and response.sql is None
    with session_scope() as session:
        from text2sql.agent.records import QueryExecution

        query = session.get(QueryExecution, response.query_id)
        assert query and query.status == "completed" and query.llm_calls == 1
        audit = session.scalars(select(QueryAudit).filter_by(query_id=response.query_id)).one()
        assert query.sql == audit.executed_sql and audit.trace_id == trace_id
        events = session.scalars(
            select(QueryTraceEvent)
            .filter_by(query_id=response.query_id)
            .order_by(QueryTraceEvent.seq)
        ).all()
        assert [e.node for e in events] == [
            "load_context",
            "retrieve",
            "understand",
            "plan",
            "execute",
            "explain",
        ]
        assert all(e.trace_id == trace_id for e in events)
        assert [e.llm_task for e in events if e.llm_task] == ["understand"]
    preview = run_query(
        QueryRequest(
            datasource_id=bundle.datasource_id,
            question="预检",
            options=QueryOptions(auto_execute=False),
        ),
        actor,
        release_id=bundle.release_id,
        initial_ir=QueryIR(metrics=["work_order_count"]),
    )
    assert preview.status == "completed" and preview.sql and preview.assumption_label
    assert not preview.execution and not preview.data
    _verify_export(response.query_id, preview.query_id)


def _verify_export(completed: str, preview: str) -> None:
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from unittest.mock import patch

    import yaml

    from text2sql.agent.cli import main
    from text2sql.core.config import get_settings
    from text2sql.semantic.models import ExampleDef

    with TemporaryDirectory() as tmp, patch.object(get_settings(), "semantic_dir", Path(tmp)):
        assert main(["export-example", preview, "--by", "fixture"]) != 0
        assert main(["export-example", completed, "--by", "fixture"]) == 0
        (path,) = (Path(tmp) / "examples").glob("*.yaml")
        example = ExampleDef.model_validate(yaml.safe_load(path.read_text())["example"])
        assert example.source_query_id == completed and example.status == "DRAFT"


def verify_agent_predictor(bundle: ReleaseBundle, output: Path) -> None:
    from unittest.mock import patch

    from tests.integration.conftest import REPO_ROOT
    from text2sql.agent.records import QueryExecution
    from text2sql.core.config import get_settings
    from text2sql.evaluation.distractors import build_distractors
    from text2sql.evaluation.models import EvalResult
    from text2sql.evaluation.predictors.agent import AgentPredictor
    from text2sql.evaluation.runner import run
    from text2sql.llm.base import LLMResponse
    from text2sql.llm.prompts import prompt_version
    from text2sql.release.bundle import load_bundle

    with (
        patch.object(
            get_settings(), "semantic_dir", REPO_ROOT / "semantic_definitions/ticket_demo"
        ),
        session_scope() as session,
    ):
        derived = build_distractors(session, count=10)
    for count, release_id in [(0, bundle.release_id), (10, derived)]:
        reply = LLMResponse(
            text='{"intent":"ANALYTICAL_QUERY","ir":{"metrics":["work_order_count"],"time_range":{"type":"RELATIVE","unit":"DAY","value":30}}}',
            model="fake",
            input_tokens=70,
            output_tokens=21,
            latency_ms=1,
        )
        fake = FakeLLM({"understand": [reply]})
        providers = [fake]
        first_turn = (
            '{"intent":"ANALYTICAL_QUERY","ir":{"metrics":["work_order_count"],'
            '"dimensions":["channel"],"time_range":{"type":"CALENDAR_TO_DATE","unit":"MONTH"}}}'
        )
        for ops in (
            '{"op":"add_filter","filter":{"dimension":"priority","op":"=","values":["高"]}}',
            '{"op":"remove_dimension","id":"channel"},{"op":"add_dimension","dimension":{"id":"priority"}}',
            '{"op":"add_filter","filter":{"dimension":"work_order_status","op":"=","values":["已取消"]}}',
        ):
            providers.append(FakeLLM({"understand": [first_turn]}))
            providers.append(FakeLLM({"edit_ir": ['{"kind":"EDIT","ops":[' + ops + "]}"]}))
        with patch("text2sql.agent.service.get_llm_provider", side_effect=providers):
            evaluation = run(
                target=bundle.snapshot.target_key(),
                root=REPO_ROOT / "benchmarks/acceptance",
                release_id=release_id,
                predictor=AgentPredictor(),
                questions=["acc_001", "acc_042", "acc_043", "acc_044"],
                output=output,
                distractors=count,
            )
        assert evaluation.status == "COMPLETED"
        assert evaluation.summary["runtime"] == {
            "prompt_version": prompt_version(),
            "model_version": "fake:scripted",
        }
        with session_scope() as session:
            results = session.scalars(select(EvalResult).filter_by(run_id=evaluation.id)).all()
            assert len(results) == 4
            for result in results:
                assert result.actual_behavior == "ANSWER" and result.result_match, (
                    result.question_id,
                    result.error_category,
                    result.compare_reason,
                )
                if result.category == "multi_turn":
                    final = session.get(QueryExecution, result.query_id)
                    assert final and final.turn_index == 1 and final.parent_query_id
                    assert final.release_id == release_id and final.trace_id == result.trace_id
            row = next(result for result in results if result.question_id == "acc_001")
            assert row.ir_field_scores == {"metrics": True, "time": True}
            assert row.candidate_agreement == 1 and row.llm_calls == 1
            assert row.context_tokens == row.llm_input_tokens == 70 and row.llm_output_tokens == 21
            audit = session.scalars(select(QueryAudit).filter_by(query_id=row.query_id)).one()
            assert audit.trace_id == row.trace_id and audit.release_id == release_id
            assert audit.datasource_id == bundle.datasource_id
            if count:
                assert load_bundle(session, release_id).datasource_id.endswith("__d10")
        assert all("gold_sql" not in str(provider.requests) for provider in providers)

        if count == 0:
            # Simulate a prompt deployment during inference with unchanged fixture data.
            with (
                patch(
                    "text2sql.release.runtime.prompt_version",
                    side_effect=[prompt_version(), "changed"],
                ),
                patch(
                    "text2sql.agent.service.get_llm_provider",
                    return_value=FakeLLM({"understand": [reply]}),
                ),
            ):
                drift = run(
                    target=bundle.snapshot.target_key(),
                    root=REPO_ROOT / "benchmarks/acceptance",
                    release_id=release_id,
                    predictor=AgentPredictor(),
                    questions=["acc_001"],
                    output=output,
                )
            assert drift.status == "INVALID" and drift.verdict == "NOT_EVALUATED"
            assert drift.summary["runtime"] == evaluation.summary["runtime"]


def verify_demo_examples(bundle: ReleaseBundle, gateway: Gateway, actor: Principal) -> None:
    """Validate each demo example against the tenant view, not only the compiler."""
    from uuid import uuid4

    from text2sql.sql.generator.compiler import compile_ir

    ctx = CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 100)
    examples = bundle.semantic.examples()
    assert len(examples) >= 15
    for example in examples:
        outcome = compile_ir(QueryIR.model_validate(example.ir), ctx)
        assert isinstance(outcome, Compiled), example.id
        result = execute_compiled(outcome, ctx, gateway, actor, uuid4().hex, auto_execute=True)
        assert isinstance(result, ExecutionResult)
        report = describe_result(result, outcome.query, outcome.ir, bundle)
        assert report.lineage and report.label, example.id
        assert not result.truncated and result.row_count > 0, example.id
        assert not any("DUPLICATE_GROUP" in warning for warning in report.warnings), example.id
