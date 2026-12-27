"""Check follow-up decisions against a real planned ticket query."""

from dataclasses import replace
from datetime import date

import pytest

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.agent.records import QueryExecution
from text2sql.clarify.ambiguity import Clarification, ClarificationOption
from text2sql.conversation.service import ContinueRequest
from text2sql.core.errors import AppError
from text2sql.llm.providers.fake import FakeLLM
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, Planned
from text2sql.planner.ir_edit import SetJoinRole, SetTimeField, SetTimeRange
from text2sql.planner.planner import plan_query
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle


@pytest.fixture
def ctx(bundle: ReleaseBundle) -> CompileContext:
    return CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 100)


@pytest.fixture
def parent(ctx: CompileContext) -> QueryExecution:
    ir = QueryIR.model_validate({"metrics": ["work_order_count"], "dimensions": ["department"]})
    planned = plan_query(ir, ctx)
    assert isinstance(planned, Planned)
    return QueryExecution(
        status="completed",
        ir=planned.ir.model_dump(mode="json"),
        question="old-question",
        sql="sql-secret",
        lineage=[{"value": "lineage-secret"}],
    )


def test_edit_prompt_excludes_stored_details_and_preserves_default_range(
    parent: QueryExecution, ctx: CompileContext
) -> None:
    from text2sql.conversation.edit_understanding import resolve_followup

    assert parent.ir
    parent.ir["filters"] = [
        {"dimension": "department", "op": "=", "values": [42], "labels": ["private-label"]}
    ]
    provider = FakeLLM({"edit_ir": ['{"kind":"EDIT","ops":[{"op":"set_limit","limit":5}]}']})
    original_limit = parent.ir["limit"]
    result = resolve_followup(ContinueRequest(message="看前五条"), parent, ctx, provider)
    assert result and result.limit == 5 and parent.ir["limit"] == original_limit
    assert result.filters[0].labels == ["private-label"]
    assert any(a.type == "DEFAULT_TIME_RANGE" for a in result.assumptions)
    data = " ".join(m.content for m in provider.requests[0].messages[1:])
    assert all(
        s in data
        for s in [
            "看前五条",
            "department",
            "work_order_count",
            "id=catalog",
            "DEFAULT_TIME_RANGE",
            "42",
        ]
    )
    assert not any(
        s in data for s in ["old-question", "sql-secret", "lineage-secret", "private-label"]
    )


def test_new_question_and_result_references(parent: QueryExecution, ctx: CompileContext) -> None:
    from text2sql.conversation.edit_understanding import resolve_followup

    provider = FakeLLM({"edit_ir": ['{"kind":"NEW_QUESTION"}', '{"kind":"UNRESOLVABLE"}']})
    assert resolve_followup(ContinueRequest(message="客户总数"), parent, ctx, provider) is None
    with pytest.raises(AppError, match="请说明具体名称或条件"):
        resolve_followup(ContinueRequest(message="第一行的客户"), parent, ctx, provider)


def test_apply_missing_target_fails_closed(parent: QueryExecution, ctx: CompileContext) -> None:
    from text2sql.conversation.edit_understanding import resolve_followup

    req = ContinueRequest(
        edits=[
            SetJoinRole(op="set_join_role", dimension="employee", join_role="WORK_ORDER_HANDLER")
        ]
    )
    with pytest.raises(AppError) as error:
        resolve_followup(req, parent, ctx, FakeLLM())
    assert error.value.code == "EDIT_TARGET_NOT_FOUND"


@pytest.fixture
def pending() -> QueryExecution:
    clarification = Clarification(
        type="JOIN_ROLE",
        question="哪个角色？",
        default_option_id="opt_1",
        options=[
            ClarificationOption(
                id="opt_1",
                label="创建者",
                edits=[
                    SetJoinRole(
                        op="set_join_role", dimension="employee", join_role="WORK_ORDER_CREATOR"
                    )
                ],
            )
        ],
        pending_ir=QueryIR.model_validate(
            {"metrics": ["work_order_count"], "dimensions": ["employee"]}
        ),
    )
    return QueryExecution(
        status="needs_clarification", clarification=clarification.model_dump(mode="json")
    )


@pytest.mark.parametrize(
    "request_body", [{"option_id": "opt_1"}, {"accept_default": True}, {"message": "创建者"}]
)
def test_pending_option_uses_saved_operations(
    pending: QueryExecution, ctx: CompileContext, request_body: dict[str, object]
) -> None:
    from text2sql.conversation.edit_understanding import resolve_followup

    provider = FakeLLM({"edit_ir": ['{"kind":"EDIT","option_id":"opt_1"}']})
    result = resolve_followup(ContinueRequest.model_validate(request_body), pending, ctx, provider)
    assert result and result.dimensions[0].join_role == "WORK_ORDER_CREATOR"
    if "message" in request_body:
        data = " ".join(m.content for m in provider.requests[0].messages[1:])
        assert "哪个角色？" in data and "创建者" in data and "opt_1" in data
    else:
        assert not provider.requests


def test_invalid_clarification_cannot_restart(pending: QueryExecution, ctx: CompileContext) -> None:
    from text2sql.conversation.edit_understanding import resolve_followup

    assert pending.clarification
    pending.clarification.update(type="ENTITY_REFERENCE", default_option_id=None)
    provider = FakeLLM({"edit_ir": ['{"kind":"NEW_QUESTION"}']})
    for action in [
        ContinueRequest(option_id="absent"),
        ContinueRequest(accept_default=True),
        ContinueRequest(message="随便"),
    ]:
        with pytest.raises(AppError, match="请从候选中选择一个"):
            resolve_followup(action, pending, ctx, provider)


def test_adjustments_follow_anchor_and_replan_independently(
    parent: QueryExecution, ctx: CompileContext
) -> None:
    from text2sql.conversation.adjustments import suggest
    from text2sql.conversation.edit_understanding import resolve_followup

    items = suggest(QueryIR.model_validate(parent.ir), ctx)
    ops = [item.edits[0] for item in items]
    assert [op.join_role for op in ops if isinstance(op, SetJoinRole)] == ["CREATOR_DEPARTMENT"]
    ranges = [op.time_range for op in ops if isinstance(op, SetTimeRange)]
    assert [(r.unit, r.value) for r in ranges] == [("DAY", 7), ("DAY", 90), ("YEAR", None)]
    field = next(op for op in ops if isinstance(op, SetTimeField))
    assert field.time_field == "t_work_order.complete_time"
    updated = resolve_followup(ContinueRequest(edits=[field]), parent, ctx, FakeLLM())
    assert updated and updated.time_range and updated.time_range.time_field == field.time_field
    planned = plan_query(updated, ctx)
    assert isinstance(planned, Planned)
    assert {
        a.type
        for a in planned.ir.assumptions
        if a.type.startswith("DEFAULT_") and a.type != "DEFAULT_FILTER"
    } == {"DEFAULT_JOIN_ROLE", "DEFAULT_TIME_RANGE"}


def test_stale_fields_and_roles_not_offered(parent: QueryExecution, ctx: CompileContext) -> None:
    from text2sql.conversation.adjustments import suggest

    stale = StaleSet(
        frozenset({("COLUMN", "t_work_order.complete_time"), ("EDGE", "work_order_creator")})
    )
    items = suggest(QueryIR.model_validate(parent.ir), replace(ctx, stale=stale))
    # A separate close_time column can remain available.
    ops = [item.edits[0] for item in items]
    assert not any(isinstance(op, SetJoinRole) for op in ops)
    assert [op.time_field for op in ops if isinstance(op, SetTimeField)] == [
        "t_work_order.close_time",
        "t_work_order.sla_deadline",
    ]
    assert sum(isinstance(op, SetTimeRange) for op in ops) == 3


def test_previous_metric_missing_after_release_change(
    ctx: CompileContext, parent: QueryExecution
) -> None:
    from text2sql.conversation.service import validate_parent
    from text2sql.security.principals import Principal

    parent.plan_mode = "IR"
    parent.ir = QueryIR(metrics=["removed_metric"]).model_dump(mode="json")
    with pytest.raises(AppError, match="元数据已更新"):
        validate_parent(parent, Principal(0, "eval", 1001, "analyst"), ctx, synthetic=True)
