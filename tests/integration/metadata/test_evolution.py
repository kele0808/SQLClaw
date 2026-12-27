"""Exercise real DDL in the isolated metadata fixture on both supported servers."""

import shutil
from pathlib import Path

import pytest
from sqlalchemy import Engine, select

from tests.integration.conftest import REPO_ROOT
from tests.integration.metadata.conftest import MysqlFixture
from text2sql.db.models import Job
from text2sql.db.system import session_scope
from text2sql.metadata.catalog.models import MetadataStaleMark
from text2sql.metadata.cli import main
from text2sql.metadata.evolution.jobs import run_sync_and_diff
from text2sql.metadata.evolution.models import MetadataChangeEvent
from text2sql.metadata.jobs import run_sync
from text2sql.metadata.release import activate_release
from text2sql.metadata.stale import load_open_stale
from text2sql.release.builder import build_candidate_release
from text2sql.release.bundle import load_active_bundle

pytestmark = pytest.mark.integration


def test_diff_against_active_then_confirm_rename(
    metadata_db: Engine, mysql_fixture: MysqlFixture, tmp_path: Path
) -> None:
    source = mysql_fixture.datasource_id
    execute = mysql_fixture.execute
    execute("DROP VIEW v_open_orders")
    execute("DROP TABLE t_work_process")
    execute("DROP TABLE t_work_order")
    execute("DROP TABLE t_customer")
    for ddl in (REPO_ROOT / "deployment/mysql/ticket_demo/schema.sql").read_text().split(";"):
        if ddl.strip():
            execute(ddl)
    run_sync("collector")
    directory = shutil.copytree(
        REPO_ROOT / "semantic_definitions/ticket_demo", tmp_path / "ticket_demo"
    )
    model = directory / "model.yaml"
    model.write_text(model.read_text().replace("t2s_business", "t2s_meta_fixture"))
    with session_scope() as session:
        rid = build_candidate_release(
            session, datasource_id=source, semantic_dir=directory, created_by="test"
        )
        activate_release(session, rid, actor="test", reason="test")
    execute("ALTER TABLE t_work_order DROP COLUMN handler_id")
    run_sync("intermediate")
    execute("ALTER TABLE t_work_order ADD COLUMN assignee_id INT NULL COMMENT '处理人编号'")
    execute("ALTER TABLE t_customer MODIFY industry_id VARCHAR(32) NULL COMMENT '客户行业编号'")
    execute("ALTER TABLE t_sla_policy DROP INDEX uk_policy")
    execute("ALTER TABLE t_employee COMMENT='changed'")
    result = run_sync_and_diff("ops")
    assert ("ex_process_department", "department") in result.impact.affected_examples
    assert run_sync_and_diff("ops").unchanged
    with session_scope() as session:
        jobs = session.scalars(select(Job)).all()
        assert len(jobs) == 1 and jobs[0].kind == "metadata.value_index"
        assert jobs[0].payload == {"datasource_id": source, "requested_by": "ops"}
        kinds = {e.kind: e.breaking for e in session.scalars(select(MetadataChangeEvent))}
        assert kinds == {
            "COLUMN_REMOVED": True,
            "COLUMN_ADDED": False,
            "COLUMN_TYPE_CHANGED": True,
            "COMMENT_CHANGED": False,
            "UNIQUE_INDEX_REMOVED": True,
        }
        stale = load_open_stale(session, source)
        assert stale.is_stale("EDGE", "work_order_handler")
        assert stale.is_stale("DIMENSION", "department")
        assert stale.is_stale("DIMENSION", "employee")
        assert not stale.is_stale("COLUMN", "t_work_order.assignee_id")
        active = load_active_bundle(session, source)
        assert "ex_process_department" not in {e.id for e in active.semantic.examples(stale)}
    assert (
        main(
            [
                "rename",
                "--type",
                "COLUMN",
                "--old",
                "t_work_order.handler_id",
                "--new",
                "t_work_order.assignee_id",
                "--by",
                "admin",
            ]
        )
        == 0
    )
    for _ in range(2):
        assert main(["diff"]) == 0
        with session_scope() as session:
            events = session.scalars(select(MetadataChangeEvent).filter_by(superseded=False)).all()
            assert sorted(e.kind for e in events) == [
                "COLUMN_RENAMED",
                "COLUMN_TYPE_CHANGED",
                "COMMENT_CHANGED",
                "UNIQUE_INDEX_REMOVED",
            ]
            marks = session.scalars(select(MetadataStaleMark)).all()
            assert all(m.change_event_id in {e.id for e in events} for m in marks)
            assert all(m.detail.count("assignee_id") <= 1 for m in marks)
            assert any(
                m.reason_code == "UNIQUENESS_LOST" and m.object_key == "work_order_sla_policy"
                for m in marks
            )

    from uuid import uuid4

    from fastapi.testclient import TestClient

    from text2sql.api.app import create_app
    from text2sql.security.access import allowed_tables
    from text2sql.security.authentication import create_principal

    with session_scope() as session:
        _, admin_key = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="admin")
        analyst, key = create_principal(
            session, user_id=uuid4().hex, tenant_id=1001, role="analyst"
        )
    user = {"Authorization": f"Bearer {key}"}
    admin = {"Authorization": f"Bearer {admin_key}"}
    with TestClient(create_app()) as client:
        path = "/api/v1/metadata/changes"
        assert client.get(path, headers=user).status_code == 403
        result_body = client.get(
            path, headers=admin, params={"to_snapshot_id": result.snapshot_id}
        ).json()
        assert len(result_body["changes"]) == 4
        assert any(m["object_key"] == "employee" for m in result_body["stale"])
        request = client.post(
            "/api/v1/access/requests",
            headers=user,
            json={"table_name": "t_employee", "reason": "报表"},
        )
        decision = client.post(
            f"/api/v1/access/requests/{request.json()['id']}/decision",
            headers=admin,
            json={"action": "APPROVE", "reason": "核实"},
        )
        assert decision.status_code == 200
    with session_scope() as session:
        assert allowed_tables(session, analyst, active) == {"t_employee"}
    execute("DROP TABLE t_employee")
    run_sync("drop")
    execute("CREATE TABLE t_employee(id INT PRIMARY KEY)")
    rebuilt = run_sync_and_diff("rebuild")
    assert [e.kind for e in rebuilt.changes if e.object_key == "t_employee"] == [
        "TABLE_REMOVED",
        "TABLE_ADDED",
    ]
    with session_scope() as session:
        assert not allowed_tables(session, analyst, active)
