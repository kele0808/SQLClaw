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
