"""Terminal states must preserve the difference between zero rows and no read."""

from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from text2sql.agent.records import QueryExecution
from text2sql.clarify.ambiguity import Clarification
from text2sql.execution.errors import GatewayError
from text2sql.execution.explain import ExplainSummary
from text2sql.execution.gateway import CheckResult
from text2sql.planner.context import Compiled, CompiledQuery
from text2sql.planner.query_ir import QueryIR
from text2sql.sql.validator.pipeline import ValidatedSql


def test_terminal_rows_cannot_be_reopened() -> None:
    from text2sql.agent.store import lock_running_query

    session = Mock(spec=Session)
    session.get.return_value = QueryExecution(status="failed")
    with pytest.raises(ValueError):
        lock_running_query(session, "q")
    session.get.assert_called_once_with(
        QueryExecution, "q", with_for_update=True, populate_existing=True
    )


def test_preview_is_not_a_successful_empty_read() -> None:
    from text2sql.agent.store import complete_preview

    query = QueryExecution(auto_execute=False, status="running", release_id=1)
    checked = CheckResult(
        ValidatedSql("SELECT 1 LIMIT 2", frozenset(), (), {}),
        ExplainSummary((), 1, False, False),
        (),
    )
    compiled = Compiled(
        QueryIR(metrics=[]),
        CompiledQuery("SELECT 1", "mysql", (8, 0, 46), frozenset(), (), (), (), ()),
    )
    complete_preview(query, compiled, checked, elapsed_ms=5)
    assert query.status == "completed" and query.row_count is None
    assert query.sql == "SELECT 1 LIMIT 2" and query.assumption_label


def test_failure_stores_public_message_only() -> None:
    from text2sql.agent.store import fail_query

    query = QueryExecution(status="running")
    error = GatewayError("DB_PERMISSION_DENIED", "EXECUTION", "sensitive-detail")
    fail_query(query, error, elapsed_ms=7, rejected=True)
    assert query.status == "rejected" and query.error_code == error.category
    assert query.error_message == error.message and "sensitive-detail" not in str(vars(query))
    with pytest.raises(ValueError):
        fail_query(query, error, elapsed_ms=8)


def test_pending_ir_is_replayable() -> None:
    from text2sql.agent.store import request_clarification

    query = QueryExecution(status="running")
    clarify = Clarification(
        type="JOIN_ROLE",
        question="按哪个角色统计？",
        options=[],
        default_option_id=None,
        pending_ir=QueryIR(metrics=["work_order_count"]),
    )
    request_clarification(query, clarify, elapsed_ms=7)
    assert query.status == "needs_clarification" and query.ir == clarify.pending_ir.model_dump(
        mode="json"
    )
    assert Clarification.model_validate(query.clarification) == clarify and query.row_count is None
