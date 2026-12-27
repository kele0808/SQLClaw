"""History, trace and feedback have different authorization boundaries."""

from datetime import UTC, date, datetime
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.agent.records import QueryExecution, QueryTraceEvent
from text2sql.agent.store import begin_query, record_node
from text2sql.api.app import create_app
from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle
from text2sql.security.audit import QueryAudit
from text2sql.security.authentication import create_principal
from text2sql.security.principals import Principal


def test_history_needs_identity() -> None:
    with TestClient(create_app()) as client:
        assert client.get("/api/v1/query/q").status_code == 401
        assert client.get("/api/v1/query/q/trace").status_code == 401
        assert (
            client.post("/api/v1/feedback", json={"query_id": "q", "rating": "up"}).status_code
            == 401
        )


def test_admin_cannot_replay_with_revoked_tables(bundle: ReleaseBundle) -> None:
    from text2sql.conversation.visibility import require_query_access

    actor = Principal(1, "admin", 1001, "admin")
    query = QueryExecution(release_id=1, datasource_id="demo", lineage=[])
    with (
        Session() as session,
        patch("text2sql.conversation.visibility.load_bundle", return_value=bundle),
        patch(
            "text2sql.conversation.visibility.allowed_tables",
            return_value=frozenset({"t_employee"}),
        ),
    ):
        query.sql = "SELECT id FROM t_employee"
        require_query_access(session, actor, query)
        query.sql = "WITH x AS (SELECT id FROM t_work_order) SELECT id FROM x"
        with pytest.raises(AppError) as exc:
            require_query_access(session, actor, query)
        assert exc.value.code == "TABLE_ACCESS_REQUIRED"
        query.sql = None
        query.ir = QueryIR(metrics=["work_order_count"]).model_dump(mode="json")
        with pytest.raises(AppError) as exc:
            require_query_access(session, actor, query)
        assert exc.value.code == "TABLE_ACCESS_REQUIRED"


@pytest.mark.integration
def test_history_and_feedback(migrated_db: Engine, bundle: ReleaseBundle) -> None:
    from text2sql.conversation.feedback import QueryFeedback

    get_settings().datasource_id = bundle.datasource_id
    with session_scope() as session:
        owner, key = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="analyst")
        _, peer_key = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="analyst")
        _, admin_key = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="admin")
        _, foreign_key = create_principal(
            session, user_id=uuid4().hex, tenant_id=1002, role="admin"
        )
        row = begin_query(
            session,
            owner,
            "demo",
            1,
            "secret question",
            date.today(),
            "history-trace",
            auto_execute=True,
        )
        record_node(session, row, "understand", datetime.now(UTC), 8)
        record_node(session, row, "plan", datetime.now(UTC), 4)
        event = session.scalars(select(QueryTraceEvent).filter_by(query_id=row.query_id)).first()
        assert event
        event.detail = {"prompt": "secret prompt"}
        row.status = "completed"
        row.plan_mode = "IR"
        row.sql = "SELECT id FROM t_employee"
        row.explain_sql = True
        row.row_count = 1
        row.error_message = "secret driver error"
        row.retrieval = {"examples": ["secret evidence"]}
        row.assumptions = [{"value": "口径", "note": "secret"}]
        for tenant in (1001, 1002):
            session.add(
                QueryAudit(
                    query_id=row.query_id,
                    trace_id=row.trace_id,
                    tenant_id=tenant,
                    datasource_id=row.datasource_id,
                    release_id=1,
                    principal_id=owner.principal_id,
                    plan_mode="IR",
                    action="EXECUTE",
                    sql_text="secret input",
                    executed_sql=row.sql,
                    sql_hash="a" * 64,
                    outcome="OK",
                    truncated=False,
                    elapsed_ms=3,
                    explain={"secret": 1},
                )
            )
    url = f"/api/v1/query/{row.query_id}"
    feedback = "/api/v1/feedback"
    body = {"query_id": row.query_id, "rating": "up", "comment": "好" * 500}
    with (
        TestClient(create_app()) as client,
        patch("text2sql.conversation.visibility.load_bundle", return_value=bundle),
        patch(
            "text2sql.conversation.visibility.allowed_tables",
            return_value=frozenset({"t_employee"}),
        ) as grants,
    ):
        for identity in (foreign_key, peer_key, admin_key, key):
            client.headers["Authorization"] = "Bearer " + identity
            if identity != key:
                assert client.post(feedback, json=body).status_code == 404
            if identity in (foreign_key, peer_key):
                assert client.get(url).status_code == client.get(url + "/trace").status_code == 404
                continue
            detail = client.get(url)
            trace = client.get(url + "/trace")
            assert "secret" not in detail.text + trace.text
            assert identity not in detail.text + trace.text
            assert detail.json()["data"] == [] and not detail.json()["data_available"]
            assert detail.json()["assumptions"] == ["口径"]
            assert detail.json()["sql"] == row.sql
            assert detail.json()["execution"]["row_count"] == 1
            assert [item["seq"] for item in trace.json()["events"]] == [1, 2]
            assert len(trace.json()["audits"]) == 1
            grants.return_value = frozenset({"t_work_order"})
            assert client.get(url).status_code == client.get(url + "/trace").status_code == 403
            grants.return_value = frozenset({"t_employee"})
        for invalid in ({"rating": "other"}, {"comment": "好" * 501}, {"principal_id": 123}):
            assert client.post(feedback, json={**body, **invalid}).status_code == 422
        receipt = client.post(feedback, json=body)
        assert receipt.status_code == 201
        with session_scope() as session:
            saved = session.get(QueryFeedback, receipt.json()["id"])
            assert saved and saved.query_id == row.query_id and saved.comment == body["comment"]
            assert saved.trace_id == receipt.headers["X-Trace-Id"]
            row.explain_sql = False
            session.add(row)
        assert client.get(url).json()["sql"] is None
        assert row.sql not in client.get(url + "/trace").text
        get_settings().datasource_id = "elsewhere"
        assert client.get(url).status_code == client.get(url + "/trace").status_code == 404
        assert client.post(feedback, json=body).status_code == 404
