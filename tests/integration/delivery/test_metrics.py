"""Service metrics must not mix tenants, model evaluations or retry attempts."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from text2sql.agent.store import begin_query, record_node
from text2sql.api.app import create_app
from text2sql.core.config import get_settings
from text2sql.db.system import session_scope
from text2sql.security.authentication import create_principal


@pytest.mark.integration
def test_metrics(migrated_db: Engine) -> None:
    source = "metrics_" + uuid4().hex
    get_settings().datasource_id = source
    now = datetime.now(UTC)
    path = "/api/v1/metrics"
    with session_scope() as session:
        admin, key = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="admin")
        other, token = create_principal(
            session, user_id=uuid4().hex, tenant_id=1002, role="analyst"
        )
    with TestClient(create_app()) as client:
        assert client.get(path).status_code == 401
        client.headers["Authorization"] = "Bearer " + token
        assert client.get(path).status_code == 403
        client.headers["Authorization"] = "Bearer " + key
        assert client.get(path + "?days=0").status_code == 422
        assert client.get(path).json()["fallback_ratio"] is None
        with session_scope() as session:
            parent = None
            for i in range(8):
                q = begin_query(
                    session,
                    other if i == 5 else admin,
                    source,
                    None,
                    "private",
                    now.date(),
                    "trace",
                    auto_execute=True,
                )
                q.created_at = now - timedelta(hours=[48, 47, 30, 2, 1, 1, 250, 1][i])
                q.elapsed_ms = 100 * (i + 1)
                q.llm_input_tokens = 10
                if i == 7:
                    q.principal_id = 0
                if i == 1:
                    q.parent_query_id = parent
                    q.has_edits = True
                    q.row_count = 0
                    q.used_draft = True
                    for _ in range(2):
                        record_node(session, q, "repair", now, 10, repair_category="TYPE")
                if i == 4:
                    record_node(session, q, "repair", now, 10, repair_category="TYPE")
                    q.plan_mode = "FALLBACK_SQL"
                    q.fallback_reason = "OTHER"
                q.status = (
                    "needs_clarification" if i in (0, 2, 3) else "failed" if i == 4 else "completed"
                )
                q.finished_at = q.created_at
                parent = q.query_id
        response = client.get(path)
        assert "private" not in response.text
        data = response.json()
        assert data["total"] == 5 and data["by_status"]["needs_clarification"] == 3
        assert data["fallback_ratio"] == 0.2 and data["fallback_by_reason"] == {"OTHER": 0.2}
        assert data["clarification_ratio"] == 0.6 and data["abandonment_ratio"] == 0.5
        assert data["adjustment_ratio"] == 1 and data["draft_ratio"] == 1
        assert data["repair_success"] == {"TYPE": 0.5}
        assert data["p50_ms"] == 300 and data["p95_ms"] == 480
        assert data["llm_tokens"] == 50 and data["trace_coverage"] == 1
        assert client.get(path + "?days=1").json()["total"] == 2
