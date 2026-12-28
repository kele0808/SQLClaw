import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from text2sql.core.errors import AppError
from text2sql.security.authentication import authenticate, create_principal, disable_principal

pytestmark = pytest.mark.integration


def test_key_identity_and_disable(migrated_db: Engine) -> None:
    with Session(migrated_db) as session, session.begin():
        principal, key = create_principal(
            session, user_id="auth-fixture", tenant_id=1001, role="analyst"
        )
        assert len(key) == 44
        assert authenticate(session, key) == principal
        with pytest.raises(AppError) as invalid:
            authenticate(session, key[:-1] + "!")
        assert invalid.value.status_code == 401
        disable_principal(session, "auth-fixture")
        with pytest.raises(AppError) as disabled:
            authenticate(session, key)
        assert disabled.value.status_code == 401
        session.rollback()


def test_disable_committed_before_usage_update_wins(migrated_db: Engine) -> None:
    from uuid import uuid4

    from sqlalchemy import event

    from text2sql.security.records import PrincipalRecord

    with Session(migrated_db) as setup, setup.begin():
        actor, key = create_principal(setup, user_id=uuid4().hex, tenant_id=1001, role="admin")

    # Insert a second transaction exactly at the write boundary. Sleep-based
    # scheduling cannot distinguish stale reads from a legitimate earlier login.
    def disable_before_update(*args: object) -> None:
        if str(args[2]).lower().startswith("update principal "):
            with Session(migrated_db) as admin, admin.begin():
                disable_principal(admin, actor.user_id)

    with migrated_db.connect() as conn, Session(conn) as session, session.begin():
        event.listen(conn, "before_cursor_execute", disable_before_update)
        with pytest.raises(AppError) as denied:
            authenticate(session, key)
        assert denied.value.status_code == 401
    with Session(migrated_db) as check:
        record = check.get(PrincipalRecord, actor.principal_id)
        assert record and not record.active and record.last_used_at is None
