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
