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
