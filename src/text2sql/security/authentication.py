"""Create and verify high-entropy API keys using the system catalog."""

import hashlib
import re
import secrets
from typing import cast

from sqlalchemy import func, update
from sqlalchemy.orm import Session

from text2sql.core.errors import AppError
from text2sql.security.principals import Principal, Role
from text2sql.security.records import PrincipalRecord

_PATTERN = re.compile(r"^t2s_[A-Za-z0-9_-]{40}$")


def create_principal(
    session: Session, *, user_id: str, tenant_id: int, role: Role, display_name: str | None = None
) -> tuple[Principal, str]:
    if (
        not user_id.strip()
        or len(user_id) > 128
        or tenant_id <= 0
        or role not in ("analyst", "pii_viewer", "admin")
    ):
        raise ValueError("invalid principal fields")
    key = "t2s_" + secrets.token_urlsafe(30)
    row = PrincipalRecord(
        user_id=user_id,
        display_name=display_name or user_id,
        tenant_id=tenant_id,
        role=role,
        api_key_hash=hashlib.sha256(key.encode()).hexdigest(),
        active=True,
    )
    session.add(row)
    session.flush()
    return Principal(row.id, row.user_id, row.tenant_id, role), key


def authenticate(session: Session, key: str) -> Principal:
    if not _PATTERN.fullmatch(key):
        raise AppError("UNAUTHENTICATED", "身份验证失败", 401)
    # A disable can commit between a SELECT and a last-used UPDATE. Let
    # PostgreSQL recheck the active key on the row it actually updates.
    row = session.execute(
        update(PrincipalRecord)
        .where(
            PrincipalRecord.api_key_hash == hashlib.sha256(key.encode()).hexdigest(),
            PrincipalRecord.active.is_(True),
            PrincipalRecord.role.in_(("analyst", "pii_viewer", "admin")),
        )
        .values(last_used_at=func.now())
        .returning(
            PrincipalRecord.id,
            PrincipalRecord.user_id,
            PrincipalRecord.tenant_id,
            PrincipalRecord.role,
        )
    ).one_or_none()
    if row is None:
        raise AppError("UNAUTHENTICATED", "身份验证失败", 401)
    return Principal(row.id, row.user_id, row.tenant_id, cast(Role, row.role))


def disable_principal(session: Session, user_id: str) -> None:
    result = session.scalar(
        update(PrincipalRecord)
        .where(PrincipalRecord.user_id == user_id)
        .values(active=False)
        .returning(PrincipalRecord.id)
    )
    if result is None:
        raise AppError("NOT_FOUND", "身份不存在", 404)
