"""Exercise real DDL in the isolated metadata fixture on both supported servers."""

from pathlib import Path

import pytest
from sqlalchemy import select

from tests.integration.metadata.conftest import MysqlFixture
from text2sql.db.models import Job
from text2sql.db.system import session_scope
from text2sql.metadata.catalog.models import MetadataStaleMark
from text2sql.metadata.cli import main
from text2sql.metadata.evolution.jobs import run_sync_and_diff
from text2sql.metadata.evolution.models import MetadataChangeEvent
from text2sql.metadata.jobs import run_sync
from text2sql.metadata.release import activate_release
from text2sql.metadata.stale import load_open_stale, mark_stale
from text2sql.release.builder import build_candidate_release
from text2sql.release.bundle import load_active_bundle

pytestmark = pytest.mark.integration


def test_diff_against_active_then_confirm_rename(
    mysql_fixture: MysqlFixture, ticket_schema: Path
) -> None:
    source = mysql_fixture.datasource_id
    execute = mysql_fixture.execute
    directory = ticket_schema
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
        # Escalate one automatic mark before the reviewer explains the removal.
        manual_id = mark_stale(
            session,
            datasource_id=source,
            object_type="COLUMN",
            object_key="t_work_order.handler_id",
            reason_code="OWNER_REVIEW",
            detail="confirm with owner",
            source="MANUAL",
            created_by="owner",
        )
        held = session.get(MetadataStaleMark, manual_id)
        assert held and held.change_event_id
        original_event = held.change_event_id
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
    for attempt in range(2):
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
            held = session.get(MetadataStaleMark, manual_id)
            renamed = next(e for e in events if e.kind == "COLUMN_RENAMED")
            assert held and held.change_event_id == renamed.id
            assert held.source == "MANUAL" and held.reason_code == "OWNER_REVIEW"
            assert held.resolved_at is None and held.detail.count("confirm with owner") == 1
            prior = session.get(MetadataChangeEvent, original_event)
            assert prior and prior.superseded and f"#{prior.id} " in held.detail
            assert all(m.change_event_id in {e.id for e in events} for m in marks)
            assert all(m.detail.count("assignee_id") <= 1 for m in marks)
            if attempt == 0:
                # Older releases appended the rename detail but kept the old link.
                held.change_event_id = original_event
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


def test_rename_requires_unambiguous_endpoints(
    mysql_fixture: MysqlFixture, ticket_schema: Path
) -> None:
    from text2sql.core.errors import AppError
    from text2sql.metadata.evolution.diff import RenameMapping, Target
    from text2sql.metadata.evolution.models import MetadataRenameMapping
    from text2sql.metadata.evolution.store import confirm_rename, reconcile

    source = mysql_fixture.datasource_id
    execute = mysql_fixture.execute
    for name in ("probe_reused", "probe_old"):
        execute(f"CREATE TABLE {name}(id INT PRIMARY KEY)")
        execute(f"ALTER TABLE t_employee ADD COLUMN {name} INT")
    run_sync("baseline")
    with session_scope() as session:
        rid = build_candidate_release(
            session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
        )
        activate_release(session, rid, actor="ops", reason="baseline")

    for name in ("probe_reused", "probe_old"):
        execute(f"DROP TABLE {name}")
        execute(f"ALTER TABLE t_employee DROP COLUMN {name}")
    run_sync("observe absence")
    for name in ("probe_reused", "probe_new"):
        execute(f"CREATE TABLE {name}(id INT PRIMARY KEY)")
        execute(f"ALTER TABLE t_employee ADD COLUMN {name} INT")
    run_sync_and_diff("replacement")

    targets: tuple[tuple[Target, str], ...] = (("TABLE", ""), ("COLUMN", "t_employee."))
    for kind, prefix in targets:
        old, reused, new = (prefix + "probe_" + part for part in ("old", "reused", "new"))
        for left, right in ((reused, new), (old, reused)):
            with session_scope() as session, pytest.raises(AppError) as invalid:
                confirm_rename(session, source, RenameMapping(kind, left, right), "ops")
            assert invalid.value.code == "RENAME_INVALID" and invalid.value.status_code == 422
        with session_scope() as session:
            assert not session.scalar(select(MetadataRenameMapping).filter_by(object_type=kind))
            confirm_rename(session, source, RenameMapping(kind, old, new), "ops")

    for _ in range(2):
        with session_scope() as session:
            result = reconcile(session, source, "ops")
            for kind, prefix in targets:
                assert {
                    (e.kind, e.object_key) for e in result.changes if e.object_type == kind
                } == {
                    (kind + "_RENAMED", prefix + "probe_old"),
                    (kind + "_REMOVED", prefix + "probe_reused"),
                    (kind + "_ADDED", prefix + "probe_reused"),
                }
