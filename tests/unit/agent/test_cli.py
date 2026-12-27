import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from text2sql.agent.service import ExecutionInfo, QueryResponse
from text2sql.api.app import create_app
from text2sql.security.records import PrincipalRecord


def test_temporary_route_retired() -> None:
    assert (
        TestClient(create_app()).post("/api/v1/agent/echo", json={"question": "工单"}).status_code
        == 404
    )


def test_ask_limits_display_only(capsys: pytest.CaptureFixture[str]) -> None:
    from text2sql.agent.cli import main

    response = QueryResponse(
        query_id="q",
        trace_id="trace",
        metadata_release_id=1,
        status="completed",
        plan_mode="IR",
        certified=True,
        sql="SELECT ...",
        data=[[i] for i in range(23)],
        execution=ExecutionInfo(success=True, elapsed_ms=5, row_count=23, truncated=False),
    )
    with (
        patch("text2sql.agent.cli.session_scope") as db,
        patch("text2sql.agent.cli.run_query", return_value=response) as run,
    ):
        db.return_value.__enter__.return_value.scalar.return_value = PrincipalRecord(
            id=7, user_id="u", tenant_id=1001, role="analyst", active=True
        )
        assert main(["ask", "工单", "--user", "u", "--as-of", "2026-06-30"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["data"]) == 20 and payload["execution"]["row_count"] == 23
    assert payload["trace_id"] == "trace" and len(response.data) == 23
    assert (
        run.call_args.args[1].tenant_id == 1001
        and str(run.call_args.kwargs["as_of"]) == "2026-06-30"
    )


def test_inactive_user_cannot_ask(capsys: pytest.CaptureFixture[str]) -> None:
    from text2sql.agent.cli import main

    with (
        patch("text2sql.agent.cli.session_scope") as db,
        patch("text2sql.agent.cli.run_query") as run,
    ):
        db.return_value.__enter__.return_value.scalar.return_value = PrincipalRecord(
            id=7, user_id="u", tenant_id=1001, role="analyst", active=False
        )
        assert main(["ask", "工单", "--user", "u", "--dry-run"]) != 0
    run.assert_not_called()
    assert not capsys.readouterr().out
