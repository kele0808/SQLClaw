"""Exercise real authentication dependencies through HTTP and PostgreSQL."""

from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete

from text2sql.api.auth import get_principal, require_role
from text2sql.api.errors import register_error_handlers
from text2sql.db.system import session_scope
from text2sql.security.authentication import create_principal, disable_principal
from text2sql.security.principals import Principal
from text2sql.security.records import PrincipalRecord

pytestmark = pytest.mark.integration


def test_http_authentication_and_live_disable(migrated_db: Engine) -> None:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/identity")
    def identity(principal: Annotated[Principal, Depends(get_principal)]) -> dict[str, int]:
        return {"tenant_id": principal.tenant_id}

    @app.get("/management")
    def management(
        principal: Annotated[Principal, Depends(require_role("admin"))],
    ) -> dict[str, str]:
        return {"user_id": principal.user_id}

    users = ("http-fixture-analyst", "http-fixture-admin")
    with session_scope() as session:
        analyst, key = create_principal(session, user_id=users[0], tenant_id=1001, role="analyst")
        admin, admin_key = create_principal(session, user_id=users[1], tenant_id=1001, role="admin")
    try:
        with TestClient(app) as client:
            for headers in (
                {},
                {"Authorization": "Basic invalid"},
                {"Authorization": "Bearer invalid"},
                {"Authorization": "Bearer t2s_" + "A" * 40},
            ):
                assert client.get("/identity", headers=headers).status_code == 401
            headers = {"Authorization": "Bearer " + key}
            assert client.get("/identity", headers=headers).json() == {
                "tenant_id": analyst.tenant_id
            }
            assert client.get("/management", headers=headers).status_code == 403
            assert client.get(
                "/management", headers={"Authorization": "Bearer " + admin_key}
            ).json() == {"user_id": admin.user_id}
            with session_scope() as session:
                disable_principal(session, analyst.user_id)
            assert client.get("/identity", headers=headers).status_code == 401
    finally:
        with session_scope() as session:
            session.execute(delete(PrincipalRecord).where(PrincipalRecord.user_id.in_(users)))
