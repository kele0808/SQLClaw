"""A conversation carries ownership and ordering, never a prior authorization."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select

from text2sql.agent.records import QueryExecution
from text2sql.api.app import create_app
from text2sql.core.config import get_settings
from text2sql.db.system import session_scope
from text2sql.security.authentication import create_principal
from text2sql.security.principals import Role

pytestmark = pytest.mark.integration


def test_http_conversation_ownership_and_serialization(migrated_db: Engine) -> None:
    def identity(role: Role = "analyst", tenant: int = 1001) -> dict[str, str]:
        with session_scope() as session:
            _, key = create_principal(session, user_id=uuid4().hex, tenant_id=tenant, role=role)
        return {"Authorization": "Bearer " + key}

    owner = identity()
    source = get_settings().datasource_id
    body = {"datasource_id": source, "question": "工单量", "options": {"explain_sql": False}}
    path = "/api/v1/query"
    with TestClient(create_app()) as client:
        assert client.post(path, json=body).status_code == 401
        first = client.post(path, json=body, headers=owner)
        assert first.status_code == 200, first.text
        data = first.json()
        assert data["status"] in {"failed", "rejected"}
        cid = data["conversation_id"]
        assert cid and not data["adjustments"]
        url = f"{path}/{data['query_id']}/continue"
        message = {"message": "看工业客户"}
        for outsider in (identity(), identity("admin"), identity("admin", 1002)):
            assert client.post(url, json=message, headers=outsider).status_code == 404
            assert (
                client.post(
                    path, json={**body, "conversation_id": cid}, headers=outsider
                ).status_code
                == 404
            )
        barrier = Barrier(2)

        def submit() -> int:
            barrier.wait(timeout=10)
            return client.post(url, json=message, headers=owner).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(submit) for _ in range(2)]
            assert sorted(c.result() for c in calls) == [200, 409]
        with session_scope() as session:
            turns = session.scalars(
                select(QueryExecution)
                .filter_by(conversation_id=cid)
                .order_by(QueryExecution.turn_index)
            ).all()
            assert [t.turn_index for t in turns] == [0, 1]
            assert turns[1].parent_query_id == turns[0].query_id
            assert not turns[0].explain_sql
            turns[1].turn_index = 19
        limit = client.post(path, json={**body, "conversation_id": cid}, headers=owner)
        assert limit.status_code == 409
        assert limit.json()["error"]["code"] == "CONVERSATION_TOO_LONG"
