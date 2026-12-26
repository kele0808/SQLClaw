"""Exercise actual JSONB projections and database ordering constraints."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import Engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from text2sql.llm.base import Attempt
from text2sql.metadata.catalog.value_store import ValueHit
from text2sql.retrieval.keyword import RetrievalResult
from text2sql.security.principals import Principal

pytestmark = pytest.mark.integration


def test_trace_projects_evidence_and_counts_reasks(migrated_db: Engine) -> None:
    from text2sql.agent.records import QueryExecution, QueryTraceEvent
    from text2sql.agent.store import begin_query, record_node, retrieval_evidence

    columns = {c["name"] for c in inspect(migrated_db).get_columns("query_execution")}
    assert {"rows", "result", "prompt", "messages"}.isdisjoint(columns)
    hit = ValueHit("t_customer.name", "private-name", 1.0, True)
    retrieval = RetrievalResult(
        ("work_order_count",),
        ("customer",),
        (),
        (),
        ("t_customer",),
        {"customer": "private-name"},
        value_hits=(hit,),
        ranked_tables=("t_customer",),
    )
    with Session(migrated_db) as session, session.begin():
        row = begin_query(
            session,
            Principal(1, "user", 1001, "analyst"),
            "demo",
            1,
            "private-question",
            date(2026, 6, 30),
            "trace",
            auto_execute=True,
        )
        row.retrieval = retrieval_evidence(retrieval)
        query_id = row.query_id
    with Session(migrated_db) as session, session.begin():
        query = session.get(QueryExecution, query_id, with_for_update=True)
        assert query and query.status == "running"
        assert query.retrieval["value_columns"] == ["t_customer.name"]
        assert "private-name" not in str(query.retrieval)
        record_node(
            session,
            query,
            "understand",
            datetime.now(UTC),
            31,
            model="fake",
            attempts=[
                Attempt("understand", 10, None, None, "LLM_UNAVAILABLE"),
                Attempt("understand", 15, 20, 4),
            ],
        )
        record_node(session, query, "plan", datetime.now(UTC), 2, error_category="UNKNOWN_METRIC")
    with Session(migrated_db) as session:
        saved = session.get(QueryExecution, query_id)
        assert saved and (saved.llm_calls, saved.llm_input_tokens, saved.llm_output_tokens) == (
            2,
            20,
            4,
        )
        events = session.scalars(
            select(QueryTraceEvent).filter_by(query_id=query_id).order_by(QueryTraceEvent.seq)
        ).all()
        assert [(e.seq, e.node, e.status) for e in events] == [
            (1, "understand", "error"),
            (2, "understand", "ok"),
            (3, "plan", "error"),
        ]
        assert events[0].input_tokens is None
        assert all(e.trace_id == "trace" and "private" not in str(e.detail) for e in events)
        with pytest.raises(IntegrityError), session.begin_nested():
            events[-1].seq = 1
            session.flush()


def test_completed_result_persists_only_metadata(migrated_db: Engine) -> None:
    from text2sql.agent.records import QueryExecution
    from text2sql.agent.results import ResultReport
    from text2sql.agent.store import begin_query, complete_query, record_node
    from text2sql.execution.explain import ExplainSummary
    from text2sql.execution.gateway import ExecutionResult, ResultColumn
    from text2sql.planner.context import MetricLineage
    from text2sql.planner.query_ir import QueryIR

    now = datetime.now(UTC)
    item = MetricLineage("n", ("t_work_order",), (), "COUNT(*)", (), "create_time", (now, now), 1)
    report = ResultReport((item,), "公开口径", "secret-row", ("TRUNCATED",))
    data = ExecutionResult(
        (ResultColumn("n", False),),
        (("secret-row",),),
        1,
        True,
        12,
        "SELECT ... LIMIT 2",
        ExplainSummary((), 1, False, False),
        (),
        1,
    )
    with Session(migrated_db) as session, session.begin():
        row = begin_query(
            session,
            Principal(1, "user", 1001, "analyst"),
            "demo",
            1,
            "工单",
            date(2026, 6, 30),
            "trace",
            auto_execute=True,
        )
        query_id = row.query_id
        complete_query(row, QueryIR(metrics=["work_order_count"]), data, report, elapsed_ms=55)
        with pytest.raises(ValueError):
            record_node(session, row, "plan", now, 1)
    with Session(migrated_db) as session:
        saved = session.get(QueryExecution, query_id)
        assert saved and saved.finished_at and saved.status == "completed"
        assert saved.sql == data.executed_sql and saved.row_count == 1 and saved.truncated
        assert saved.lineage[0]["metadata_release_id"] == 1 and saved.assumption_label == "公开口径"
        assert "secret-row" not in str(vars(saved))
