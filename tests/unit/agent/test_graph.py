"""Drive the compiled product graph with deterministic model scripts."""

import json
from datetime import date
from unittest.mock import Mock, patch

import pytest

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.execution.gateway import Gateway
from text2sql.llm.providers.fake import FakeLLM
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle
from text2sql.retrieval.keyword import RetrievalResult
from text2sql.security.principals import Principal


@pytest.fixture
def ctx(bundle: ReleaseBundle) -> CompileContext:
    return CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 10)


def test_modification_cannot_reach_execution(ctx: CompileContext) -> None:
    from text2sql.agent.graph import run_workflow

    provider = FakeLLM({"understand": ['{"intent":"DATA_MODIFICATION"}']})
    gateway = Mock(spec=Gateway)
    with patch(
        "text2sql.agent.graph.retrieve", return_value=RetrievalResult((), (), (), (), (), {})
    ):
        state = run_workflow(
            ctx, provider, gateway, Principal(1, "user", 1001, "analyst"), "q", "删除工单"
        )
    assert state["status"] == "rejected"
    gateway.execute.assert_not_called()


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"metrics": [], "plan_mode": "FALLBACK_SQL"}, "failed"),
        ({"metrics": ["work_order_count"], "dimensions": ["employee"]}, "needs_clarification"),
        (
            {
                "metrics": ["work_order_count"],
                "filters": [{"column": "t_work_order.tenant_id", "op": "=", "values": [2]}],
            },
            "rejected",
        ),
    ],
)
def test_initial_ir_rechecks_current_policy(
    ctx: CompileContext, payload: dict[str, object], expected: str
) -> None:
    from text2sql.agent.graph import run_workflow

    provider = FakeLLM(isolated_evaluation=True)
    gateway = Mock(spec=Gateway)
    state = run_workflow(
        ctx,
        provider,
        gateway,
        Principal(1, "user", 1001, "analyst"),
        "q",
        "续问",
        initial_ir=QueryIR.model_validate(payload),
    )
    assert state["status"] == expected
    if expected == "failed":
        assert state["error"].code == "OUT_OF_COVERAGE"
    if expected == "needs_clarification":
        assert state["clarification"].type == "JOIN_ROLE"
    assert not provider.requests and not gateway.mock_calls


def test_repair_can_lead_to_clarification(ctx: CompileContext) -> None:
    from text2sql.agent.graph import run_workflow

    provider = FakeLLM(
        {"repair_ir": [json.dumps({"metrics": ["work_order_count"], "dimensions": ["employee"]})]}
    )
    gateway = Mock(spec=Gateway)
    state = run_workflow(
        ctx,
        provider,
        gateway,
        Principal(1, "user", 1001, "analyst"),
        "q",
        "按员工",
        initial_ir=QueryIR(metrics=["unknown"]),
    )
    assert state["status"] == "needs_clarification" and not gateway.mock_calls
    assert [r.task for r in provider.requests] == ["repair_ir"]


def test_expiration_stops_before_retrieval(ctx: CompileContext) -> None:
    from text2sql.agent.graph import run_workflow

    provider = FakeLLM()
    provider.budget.deadline = 0
    gateway = Mock(spec=Gateway)
    with patch("text2sql.agent.graph.retrieve") as retrieval:
        state = run_workflow(
            ctx, provider, gateway, Principal(1, "user", 1001, "analyst"), "q", "工单量"
        )
    assert state["status"] == "failed" and state["error"].code == "AGENT_DEADLINE_EXCEEDED"
    retrieval.assert_not_called()
    assert not provider.requests and not gateway.mock_calls


def test_late_preview_never_completes(ctx: CompileContext) -> None:
    from text2sql.agent.graph import run_workflow
    from text2sql.execution.gateway import CheckResult
    from text2sql.sql.validator.pipeline import ExecutionRequest

    provider = FakeLLM()
    gateway = Mock(spec=Gateway)

    def late(req: ExecutionRequest) -> CheckResult:
        provider.budget.deadline = 0
        return Mock(spec=CheckResult)

    gateway.check.side_effect = late
    state = run_workflow(
        ctx,
        provider,
        gateway,
        Principal(1, "user", 1001, "analyst"),
        "q",
        "预检",
        initial_ir=QueryIR(metrics=["work_order_count"]),
        auto_execute=False,
    )
    assert state["status"] == "failed" and state["error"].code == "AGENT_DEADLINE_EXCEEDED"
    assert "preview" not in state


def test_gateway_caps_each_stage_at_remaining_time(ctx: CompileContext) -> None:
    from text2sql.execution.errors import GatewayError
    from text2sql.sql.validator.pipeline import ExecutionRequest

    req = ExecutionRequest(
        "SELECT 1",
        Principal(1, "user", 1001, "analyst"),
        ctx.bundle,
        ctx.stale,
        "IR",
        "q",
        10,
        deadline_monotonic=101.5,
    )
    with patch("text2sql.sql.validator.pipeline.monotonic", side_effect=[100, 101, 102]):
        assert req.timeout(3) == 1.5
        assert req.timeout(10) == 0.5
        with pytest.raises(GatewayError, match="TIMEOUT"):
            req.timeout(10)


def test_partial_access_scopes_retrieval_and_prompt(ctx: CompileContext) -> None:
    from dataclasses import replace

    from tests.unit.semantic.conftest import DEMO
    from tests.unit.semantic.test_validation import example
    from text2sql.agent.graph import run_workflow
    from text2sql.semantic.loader import build_semantic_model, load_definitions

    source = ctx.bundle
    ex = example(metrics=["customer_count"])
    model = build_semantic_model(
        load_definitions(DEMO).model_copy(update={"examples": (ex,)}),
        source.snapshot,
        source.join_graph,
    )
    ctx = replace(ctx, bundle=replace(source, semantic=model))
    provider = FakeLLM({"understand": ['{"intent":"OUT_OF_COVERAGE"}']})
    tables = frozenset({"t_work_order", "t_employee"})
    with patch("text2sql.retrieval.keyword.search_values", return_value=[]) as search:
        state = run_workflow(
            ctx,
            provider,
            Mock(spec=Gateway),
            Principal(1, "user", 1001, "analyst"),
            "q",
            "演示问题 客户数 处理记录 工单量",
            permitted_tables=tables,
        )
    result = state["retrieval"]
    assert set(result.tables) <= tables and not result.examples
    assert "customer_count" not in result.metrics and "处理记录" not in result.terms
    assert {key.split(".")[0] for key in search.call_args.kwargs["columns"]} <= tables
    prompt = str(provider.requests)
    assert "work_order_count" in prompt and "WORK_ORDER_CREATOR" in prompt
    assert "PROCESS_OPERATOR" not in prompt and "customer_count" not in prompt
    assert "t_customer" not in prompt and "t_work_process" not in prompt
    assert ctx.bundle.semantic.metric("customer_count") and ctx.bundle.semantic.examples()


@pytest.mark.parametrize("source", ["initial", "model", "repair"])
def test_denied_ir_never_reaches_clarification_or_entity_lookup(
    ctx: CompileContext, source: str
) -> None:
    from text2sql.agent.graph import run_workflow

    ir = QueryIR.model_validate(
        {
            "metrics": ["work_order_count"],
            "filters": [{"dimension": "employee", "op": "="}],
        }
    )
    proposal = {
        "intent": "ANALYTICAL_QUERY",
        "ir": ir.model_dump(),
        "entity_mentions": [{"dimension": "employee", "text": "李"}],
    }
    provider = FakeLLM({"understand": [json.dumps(proposal)], "repair_ir": [ir.model_dump_json()]})
    initial = {"model": None, "repair": QueryIR(metrics=["unknown"]), "initial": ir}
    gateway = Mock(spec=Gateway)
    with (
        patch(
            "text2sql.agent.graph.retrieve", return_value=RetrievalResult((), (), (), (), (), {})
        ),
        patch("text2sql.agent.entities.search_values") as search,
    ):
        state = run_workflow(
            ctx,
            provider,
            gateway,
            Principal(1, "user", 1001, "analyst"),
            "q",
            "李",
            initial_ir=initial[source],
            permitted_tables=frozenset({"t_work_order"}),
        )
    assert state["status"] == "rejected" and state["error"].code == "TABLE_ACCESS_REQUIRED"
    assert len(provider.requests) == int(source != "initial")
    assert not gateway.mock_calls and not search.called and "clarification" not in state


@pytest.mark.parametrize(
    "payload",
    [
        {"dimensions": ["tag"]},
        {"source": {"link_dimension": "tag", "ir": {"metrics": ["customer_count"]}}},
        {"time_range": {"type": "ALL", "time_field": "t_customer.created_at"}},
        {"filters": [{"column": "t_customer.id", "op": "=", "values": [1]}]},
    ],
)
def test_implicit_and_nested_denials(ctx: CompileContext, payload: dict[str, object]) -> None:
    from text2sql.agent.graph import run_workflow

    provider = FakeLLM()
    gateway = Mock(spec=Gateway)
    state = run_workflow(
        ctx,
        provider,
        gateway,
        Principal(1, "user", 1001, "analyst"),
        "q",
        "查询",
        initial_ir=QueryIR.model_validate({"metrics": ["work_order_count"], **payload}),
        permitted_tables=frozenset({"t_work_order", "t_tag"}),
    )
    assert state["status"] == "rejected" and state["error"].code == "TABLE_ACCESS_REQUIRED"
    assert not provider.requests and not gateway.mock_calls


def test_visible_role_reused_by_hidden_path(ctx: CompileContext) -> None:
    from text2sql.agent.graph import run_workflow
    from text2sql.execution.gateway import CheckResult

    provider = FakeLLM()
    gateway = Mock(spec=Gateway)
    gateway.check.return_value = Mock(spec=CheckResult)
    state = run_workflow(
        ctx,
        provider,
        gateway,
        Principal(1, "user", 1001, "analyst"),
        "q",
        "查询",
        initial_ir=QueryIR.model_validate(
            {
                "metrics": ["customer_count"],
                "dimensions": [{"id": "industry", "join_role": "CUSTOMER_INDUSTRY"}],
            }
        ),
        auto_execute=False,
        permitted_tables=frozenset({"t_customer", "t_industry"}),
    )
    assert state["status"] == "completed"
    gateway.check.assert_called_once()


def test_empty_scope_stops_before_retrieval(ctx: CompileContext) -> None:
    from text2sql.agent.graph import run_workflow

    provider = FakeLLM()
    with patch("text2sql.agent.graph.retrieve") as retrieve:
        state = run_workflow(
            ctx,
            provider,
            Mock(spec=Gateway),
            Principal(1, "user", 1001, "analyst"),
            "q",
            "查询",
            permitted_tables=frozenset(),
        )
    assert state["status"] == "rejected" and state["error"].code == "TABLE_ACCESS_REQUIRED"
    assert not retrieve.called and not provider.requests


@pytest.mark.parametrize("status", ["DRAFT", "REVIEWING", "VERIFIED"])
def test_draft_metric_is_distinct_from_reviewing(ctx: CompileContext, status: str) -> None:
    from text2sql.agent.service import _uses_draft
    from text2sql.planner.query_ir import Assumption

    semantic = ctx.bundle.semantic
    metric = semantic.metric("work_order_count").model_copy(update={"status": status})
    ir = QueryIR(
        metrics=["work_order_count"],
        assumptions=[
            Assumption(type="METRIC_STATUS", source=metric.name, value="口径未经业务确认")
        ],
    )
    with patch.object(semantic, "metric", return_value=metric):
        assert _uses_draft(ir, semantic) is (status == "DRAFT")
