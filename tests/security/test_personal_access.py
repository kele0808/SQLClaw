"""The AST's complete physical lineage determines which grants are required."""

from unittest.mock import patch

import pytest

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.core.config import get_settings
from text2sql.execution.errors import GatewayError
from text2sql.execution.gateway import Gateway
from text2sql.metadata.stale import StaleSet
from text2sql.release.bundle import ReleaseBundle
from text2sql.security.principals import Principal
from text2sql.sql.validator.pipeline import ExecutionRequest


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT e.id FROM t_employee AS e",
        "SELECT id FROM (SELECT id FROM t_employee) t_work_order",
        "WITH t AS (SELECT id FROM t_employee) SELECT id FROM t",
        "SELECT id FROM t_work_order UNION ALL SELECT id FROM t_employee",
        "SELECT w.id FROM t_work_order w JOIN t_employee e ON w.handler_id=e.id",
    ],
)
def test_admin_cannot_substitute_retrieval_for_grant(bundle: ReleaseBundle, sql: str) -> None:
    settings = get_settings()
    settings.datasource_id = bundle.datasource_id
    gateway = Gateway(settings)
    request = ExecutionRequest(
        sql,
        Principal(1, "admin", 1001, "admin"),
        bundle,
        StaleSet(frozenset()),
        "IR",
        "personal",
        5,
        allowed_tables=frozenset({"t_employee", "t_work_order"}),
    )
    with (
        patch("text2sql.execution.gateway.session_scope"),
        patch("text2sql.execution.gateway.allowed_tables", return_value={"t_work_order"}),
        patch("text2sql.execution.gateway.record_audit") as audit,
        patch.object(gateway.pools, "connection") as connect,
        patch.object(gateway.cost, "explain") as explain,
    ):
        for operation in (gateway.check, gateway.execute):
            with pytest.raises(GatewayError) as caught:
                operation(request)
            assert caught.value.category == "TABLE_ACCESS_REQUIRED"
            assert caught.value.status_code == 403 and not caught.value.retryable
            assert "申请" in caught.value.message
            assert audit.call_args.kwargs["error"] is caught.value
        connect.assert_not_called()
        explain.assert_not_called()
    gateway.close()


def test_evaluation_fingerprint_does_not_enable_a_product_user() -> None:
    from text2sql.agent.service import QueryRequest, run_query
    from text2sql.core.errors import AppError

    request = QueryRequest(datasource_id=get_settings().datasource_id, question="工单量")
    with patch("text2sql.agent.service._run") as dispatch, pytest.raises(AppError) as denied:
        run_query(
            request,
            Principal(1, "eval", 1001, "analyst"),
            release_id=1,
            evaluation_fingerprint="fake",
        )
    assert denied.value.status_code == 403
    dispatch.assert_not_called()
