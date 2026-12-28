"""A valid identity at HTTP entry can be obsolete when the handler writes."""

from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import update

from tests.integration.metadata.conftest import MysqlFixture
from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.metadata.release import activate_release
from text2sql.release.builder import build_candidate_release
from text2sql.release.bundle import load_active_bundle
from text2sql.security.access import apply, decide
from text2sql.security.authentication import create_principal, disable_principal
from text2sql.security.records import PrincipalRecord, TableAccessRequest

pytestmark = pytest.mark.integration


def test_recheck_actor_at_write(mysql_fixture: MysqlFixture, ticket_schema: Path) -> None:
    source = mysql_fixture.datasource_id
    with session_scope() as session:
        rid = build_candidate_release(
            session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
        )
        activate_release(session, rid, actor="ops", reason="fixture")
        bundle = load_active_bundle(session, source)
        user, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="analyst")
        reviewer, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="admin")
        other, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="admin")
        request_id = apply(session, user, bundle, "t_work_order", "report").id

    with session_scope() as session:
        session.execute(
            update(PrincipalRecord)
            .where(PrincipalRecord.id == reviewer.principal_id)
            .values(role="analyst")
        )
    for action in ("APPROVE", "DENY"):
        with pytest.raises(AppError) as denied, session_scope() as session:
            decide(session, reviewer, source, request_id, action, "stale role")
        assert denied.value.status_code == 403

    with session_scope() as session:
        row = session.get(TableAccessRequest, request_id)
        assert row and row.status == "PENDING" and row.reviewed_by is None
        decide(session, other, source, request_id, "APPROVE", "independent")
    with session_scope() as session:
        disable_principal(session, other.user_id)
        disable_principal(session, user.user_id)
    with pytest.raises(AppError) as revoked, session_scope() as session:
        decide(session, other, source, request_id, "REVOKE", "disabled reviewer")
    assert revoked.value.status_code == 403
    with pytest.raises(AppError) as disabled, session_scope() as session:
        apply(session, user, bundle, "t_customer", "disabled applicant")
    assert disabled.value.status_code == 403
    with session_scope() as session:
        row = session.get(TableAccessRequest, request_id)
        assert row and row.status == "APPROVED" and row.revoked_by is None


def test_same_name_does_not_restore_grants(
    mysql_fixture: MysqlFixture, ticket_schema: Path
) -> None:
    """Even an identical schema cannot make an old UUID authoritative again."""
    from text2sql.metadata.jobs import run_sync
    from text2sql.metadata.publisher import rollback_release
    from text2sql.metadata.stale import load_open_stale
    from text2sql.security.access import allowed_tables, personal_status

    source = mysql_fixture.datasource_id

    def activate() -> None:
        with session_scope() as session:
            rid = build_candidate_release(
                session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
            )
            activate_release(session, rid, actor="ops", reason="fixture")

    activate()
    with session_scope() as session:
        original = load_active_bundle(session, source)
        reader, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="analyst")
        waiting, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="analyst")
        admin, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="admin")
        granted = apply(session, reader, original, "t_employee", "report")
        pending = apply(session, waiting, original, "t_employee", "report")
        decide(session, admin, source, granted.id, "APPROVE", "confirmed")
        assert allowed_tables(session, reader, original) == {"t_employee"}

    # Observe the absence before the name returns. A drop/create entirely
    # between snapshots cannot be detected from identical structure alone.
    mysql_fixture.execute("RENAME TABLE t_employee TO t_employee_previous")
    run_sync("ops")
    mysql_fixture.execute("RENAME TABLE t_employee_previous TO t_employee")
    run_sync("ops")
    activate()
    with session_scope() as session:
        current = load_active_bundle(session, source)
        assert not allowed_tables(session, reader, original)
        assert personal_status(session, reader, current)["t_employee"] == "NOT_GRANTED"
        with pytest.raises(AppError) as stale:
            decide(session, admin, source, pending.id, "APPROVE", "old request")
        assert stale.value.status_code == 409
        fresh = apply(session, reader, current, "t_employee", "reapply")
        assert fresh.table_uuid != granted.table_uuid and fresh.status == "PENDING"

    # Restoring the pointer cannot restore the physical object or its grants.
    with pytest.raises(AppError) as incompatible, session_scope() as session:
        rollback_release(session, datasource_id=source, actor="ops", reason="restore")
    assert incompatible.value.code == "RELEASE_GATE_FAILED"
    with session_scope() as session:
        assert load_active_bundle(session, source).release_id == current.release_id
        report = rollback_release(
            session, datasource_id=source, actor="ops", reason="emergency", force=True
        )
        assert ("TABLE", "t_employee") in report.incompatible
    with session_scope() as session:
        restored = load_active_bundle(session, source)
        assert restored.release_id == original.release_id
        assert load_open_stale(session, source).is_stale("TABLE", "t_employee")
        assert not allowed_tables(session, reader, restored)
        assert "t_employee" not in personal_status(session, reader, restored)
        with pytest.raises(AppError) as blocked:
            decide(session, admin, source, fresh.id, "APPROVE", "wrong version")
        assert blocked.value.status_code == 409


@pytest.mark.parametrize("revoke", [False, True])
def test_cached_request_cannot_overwrite_decision(
    mysql_fixture: MysqlFixture, ticket_schema: Path, revoke: bool
) -> None:
    source = mysql_fixture.datasource_id
    with session_scope() as session:
        rid = build_candidate_release(
            session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
        )
        activate_release(session, rid, actor="ops", reason="fixture")
        bundle = load_active_bundle(session, source)
        user, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="analyst")
        first, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="admin")
        second, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="admin")
        key = apply(session, user, bundle, "t_employee", "report").id
        if revoke:
            decide(session, first, source, key, "APPROVE", "initial")

    with session_scope() as reader:
        cached = reader.get(TableAccessRequest, key)
        assert cached and cached.status == ("APPROVED" if revoke else "PENDING")
        with session_scope() as writer:
            decide(writer, first, source, key, "REVOKE" if revoke else "DENY", "original")
        with pytest.raises(AppError) as conflict:
            decide(reader, second, source, key, "REVOKE" if revoke else "APPROVE", "late")
        assert conflict.value.status_code == 409

    with session_scope() as session:
        row = session.get(TableAccessRequest, key)
        assert row and row.status == ("REVOKED" if revoke else "DENIED")
        assert (row.revoked_by if revoke else row.reviewed_by) == first.principal_id
        assert (row.revoke_reason if revoke else row.review_reason) == "original"


def test_catalog_stays_stable_until_access_commit(
    mysql_fixture: MysqlFixture, ticket_schema: Path
) -> None:
    from psycopg.errors import LockNotAvailable
    from sqlalchemy import select
    from sqlalchemy.exc import OperationalError

    from text2sql.metadata.catalog.models import MetadataDatasource

    source = mysql_fixture.datasource_id

    def probe_writer() -> None:
        with session_scope() as writer:
            assert (
                writer.scalar(
                    select(MetadataDatasource.datasource_id)
                    .filter_by(datasource_id=source)
                    .with_for_update(nowait=True)
                )
                == source
            )

    def assert_blocked() -> None:
        with pytest.raises(OperationalError) as blocked:
            probe_writer()
        assert isinstance(blocked.value.orig, LockNotAvailable)

    with session_scope() as session:
        rid = build_candidate_release(
            session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
        )
        activate_release(session, rid, actor="ops", reason="fixture")
        bundle = load_active_bundle(session, source)
        user, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="analyst")
        admin, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="admin")

    with session_scope() as session:
        key = apply(session, user, bundle, "t_employee", "report").id
        assert_blocked()
    probe_writer()
    with session_scope() as session:
        decide(session, admin, source, key, "APPROVE", "verified")
        assert_blocked()
    probe_writer()
    with session_scope() as session:
        decide(session, admin, source, key, "REVOKE", "cleanup")
        probe_writer()


def test_application_rechecks_active_snapshot_after_rollback(
    mysql_fixture: MysqlFixture, ticket_schema: Path
) -> None:
    """A rollback may hide a table without retiring its live catalog identity."""
    from text2sql.metadata.jobs import run_sync

    source = mysql_fixture.datasource_id
    with session_scope() as session:
        baseline = build_candidate_release(
            session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
        )
        activate_release(session, baseline, actor="ops", reason="baseline")
        user, _ = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="analyst")

    mysql_fixture.execute("CREATE TABLE t_new_report(id INT PRIMARY KEY)")
    run_sync("ops")
    with session_scope() as session:
        expanded = build_candidate_release(
            session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
        )
        activate_release(session, expanded, actor="ops", reason="expanded")
        displayed = load_active_bundle(session, source)
        assert displayed.snapshot.table("t_new_report")

    with session_scope() as session:
        activate_release(session, baseline, actor="ops", reason="restore baseline")
    with session_scope() as session:
        with pytest.raises(AppError) as hidden:
            apply(session, user, displayed, "t_new_report", "stale form")
        assert hidden.value.status_code == 404
        # An unchanged UUID shared across the two snapshots remains eligible.
        assert apply(session, user, displayed, "t_employee", "report").status == "PENDING"
