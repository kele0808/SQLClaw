"""A caller cannot redirect collection or read unrelated queue payloads."""

from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from text2sql.api.app import create_app
from text2sql.core.config import get_settings
from text2sql.db.models import Job
from text2sql.db.system import session_scope
from text2sql.security.authentication import create_principal


def test_operations_require_authentication() -> None:
    with TestClient(create_app()) as client:
        assert client.get("/api/v1/datasources").status_code == 401
        assert client.post("/api/v1/metadata/sync").status_code == 401
        assert client.get("/api/v1/jobs/1").status_code == 401


@pytest.mark.integration
def test_sync_uses_server_identity(migrated_db: Engine) -> None:
    with session_scope() as session:
        admin, key = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="admin")
        _, other = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="analyst")
    source = get_settings().datasource_id
    sync = "/api/v1/metadata/sync"
    with TestClient(create_app()) as client:
        client.headers["Authorization"] = "Bearer " + other
        assert client.get("/api/v1/datasources").json()[0]["datasource_id"] == source
        assert client.post(sync).status_code == 403
        assert client.get("/api/v1/jobs/1").status_code == 403
        client.headers["Authorization"] = "Bearer " + key
        assert client.post(sync, json={"requested_by": "somebody"}).status_code == 422
        queued = client.post(sync)
        assert queued.status_code == 202
        job_id = queued.json()["job_id"]
        path = f"/api/v1/jobs/{job_id}"
        status = client.get(path).json()
        assert status["trace_id"] == queued.headers["X-Trace-Id"]
        assert status["kind"] == "metadata.sync_and_diff" and "payload" not in status
        with session_scope() as session:
            job = session.get(Job, job_id)
            assert job and job.payload == {"datasource_id": source, "requested_by": admin.user_id}
            job.last_error = "secret driver data"
        assert "secret" not in client.get(path).text
        get_settings().datasource_id = "other"
        assert client.get(path).status_code == 404
