"""Exercise real API identities against the same catalog and gateway as the agent."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from text2sql.agent.service import QueryRequest, run_query
from text2sql.api.app import create_app
from text2sql.db.system import session_scope
from text2sql.execution.errors import GatewayError
from text2sql.execution.explain import ExplainSummary
from text2sql.execution.gateway import Gateway
from text2sql.metadata.release import activate_release
from text2sql.metadata.stale import StaleSet
from text2sql.release.bundle import ReleaseBundle
from text2sql.security.authentication import create_principal
from text2sql.security.principals import Principal, Role
from text2sql.sql.validator.pipeline import ExecutionRequest, ValidatedSql


def verify_access(bundle: ReleaseBundle, gateway: Gateway) -> tuple[Principal, Principal]:
    def identity(role: Role, tenant: int = 1001) -> tuple[Principal, dict[str, str]]:
        with session_scope() as session:
            actor, key = create_principal(session, user_id=uuid4().hex, tenant_id=tenant, role=role)
        return actor, {"Authorization": f"Bearer {key}"}

    with session_scope() as session:
        activate_release(session, bundle.release_id, actor="test", reason="access fixture")
    analyst, user = identity("analyst")
    viewer, pii = identity("pii_viewer")
    admin, reviewer = identity("admin")
    _, other = identity("admin", 1002)
    client = TestClient(create_app())
    base = "/api/v1/access"
    table = "t_work_order"
    body = {"table_name": table, "reason": "月报"}
    decision = {"action": "APPROVE", "reason": "核实职责"}

    def submit(headers: dict[str, str], name: str) -> str:
        result = client.post(base + "/requests", headers=headers, json={**body, "table_name": name})
        assert result.status_code == 201, result.text
        return f"{base}/requests/{result.json()['id']}/decision"

    assert client.get(base + "/tables").status_code == 401
    assert client.get(base + "/reviews", headers=user).status_code == 403
    assert (
        client.post(
            base + "/requests", headers=user, json={**body, "principal_id": admin.principal_id}
        ).status_code
        == 422
    )
    assert client.post(submit(reviewer, table), headers=reviewer, json=decision).status_code == 403
    with patch("text2sql.agent.service.get_llm_provider") as provider:
        denied = run_query(
            QueryRequest(datasource_id=bundle.datasource_id, question="工单量"), analyst
        )
        assert (
            denied.status == "rejected"
            and denied.error
            and denied.error.code == "TABLE_ACCESS_REQUIRED"
        )
        assert denied.metadata_release_id == bundle.release_id
        provider.assert_not_called()
    # Independent HTTP requests race on the same (person, table) pair.
    barrier = Barrier(2)

    def race_submit() -> int:
        barrier.wait(timeout=10)
        return client.post(base + "/requests", headers=user, json=body).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(race_submit) for _ in range(2)]
        assert sorted(f.result() for f in attempts) == [201, 409]
    pending = client.get(base + "/requests", headers=user).json()
    assert len(pending) == 1
    url = f"{base}/requests/{pending[0]['id']}/decision"
    assert client.get(base + "/tables", headers=user).json()[table] == "PENDING"
    assert client.post(base + "/requests", headers=user, json=body).status_code == 409
    assert client.post(url, headers=other, json=decision).status_code == 404
    assert client.post(url, headers=user, json=decision).status_code == 403

    def race_approve() -> int:
        barrier.wait(timeout=10)
        return client.post(url, headers=reviewer, json=decision).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        decisions = [pool.submit(race_approve) for _ in range(2)]
        assert sorted(f.result() for f in decisions) == [200, 409]
    assert client.get(base + "/tables", headers=user).json()[table] == "APPROVED"
    assert client.get(base + "/tables", headers=pii).json()[table] == "NOT_GRANTED"
    assert client.get(base + "/requests", headers=pii).json() == []
    assert any(
        row["user_id"] == analyst.user_id
        for row in client.get(base + "/reviews", headers=reviewer).json()
    )
    request = ExecutionRequest(
        "SELECT id FROM t_work_order", analyst, bundle, StaleSet(frozenset()), "IR", "grant-test", 2
    )
    gateway.check(request)
    for actor in (viewer, admin, replace(analyst, user_id="other")):
        with pytest.raises(GatewayError, match="申请"):
            gateway.execute(replace(request, principal=actor))

    # Revoke between cost estimation and fetching, with a separate API transaction.
    explain = gateway.cost.explain

    def revoke(checked: ValidatedSql, req: ExecutionRequest) -> ExplainSummary:
        result = explain(checked, req)
        response = client.post(
            url, headers=reviewer, json={"action": "REVOKE", "reason": "职责变化"}
        )
        assert response.json()["review_reason"] == decision["reason"]
        return result

    with (
        patch.object(gateway.cost, "explain", side_effect=revoke),
        pytest.raises(GatewayError, match="申请"),
    ):
        gateway.execute(request)
    with pytest.raises(GatewayError, match="申请"):
        gateway.check(request)
    assert (
        client.post(
            submit(user, table), headers=reviewer, json={**decision, "action": "DENY"}
        ).status_code
        == 200
    )

    # Subsequent compiler fixtures need the complete demo graph. Each grant
    # follows the same approval route as the single-table scenario above.
    for t in bundle.snapshot.tables:
        assert client.post(submit(user, t.name), headers=reviewer, json=decision).status_code == 200
    assert (
        client.post(submit(pii, "t_employee"), headers=reviewer, json=decision).status_code == 200
    )
    client.close()
    return analyst, viewer
