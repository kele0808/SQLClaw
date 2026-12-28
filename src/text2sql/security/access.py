"""Personal table grants bound to the catalog identity, never just its name."""

from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from text2sql.core.errors import AppError
from text2sql.metadata.catalog.models import MetadataDatasource
from text2sql.metadata.catalog.models import MetadataObjectIdentity as Identity
from text2sql.release.bundle import ReleaseBundle, load_active_bundle
from text2sql.security.principals import Principal
from text2sql.security.records import PrincipalRecord, TableAccessRequest

type Action = Literal["APPROVE", "DENY", "REVOKE"]


def _lock_live_table(session: Session, source: str, name: str) -> UUID | None:
    """Keep the active release and catalog identity stable through the grant write."""
    # Both snapshot sync and pointer changes write-lock this row. Acquire
    # FOR SHARE before reading the pointer so a waiting reader sees their commit.
    locked = session.scalar(
        select(MetadataDatasource.datasource_id)
        .filter_by(datasource_id=source)
        .with_for_update(read=True)
    )
    if locked is None:
        return None
    current = load_active_bundle(session, source).snapshot.table(name)
    if current is None or current.name != name:
        return None
    # Sync can retire an identity before a replacement release is published.
    return session.scalar(
        select(Identity.object_uuid).where(
            Identity.datasource_id == source,
            Identity.object_type == "TABLE",
            Identity.object_key == name,
            Identity.object_uuid == current.object_uuid,
            Identity.retired_at_snapshot_id.is_(None),
        )
    )


def personal_status(session: Session, actor: Principal, bundle: ReleaseBundle) -> dict[str, str]:
    # Recheck identity even for long-running requests and trusted local callers.
    grants = (
        select(TableAccessRequest.table_uuid, TableAccessRequest.status)
        .join(PrincipalRecord, PrincipalRecord.id == TableAccessRequest.principal_id)
        .where(
            PrincipalRecord.id == actor.principal_id,
            PrincipalRecord.tenant_id == actor.tenant_id,
            PrincipalRecord.user_id == actor.user_id,
            PrincipalRecord.role == actor.role,
            PrincipalRecord.active.is_(True),
            TableAccessRequest.tenant_id == actor.tenant_id,
            TableAccessRequest.datasource_id == bundle.datasource_id,
            TableAccessRequest.status.in_(("APPROVED", "PENDING")),
        )
    )
    # Read retirement and approval in one PostgreSQL statement. A pinned
    # snapshot can contain a name whose current identity has already changed.
    personal = grants.subquery()
    rows = session.execute(
        select(Identity.object_key, Identity.object_uuid, personal.c.status)
        .outerjoin(personal, personal.c.table_uuid == Identity.object_uuid)
        .where(
            Identity.datasource_id == bundle.datasource_id,
            Identity.object_type == "TABLE",
            Identity.retired_at_snapshot_id.is_(None),
        )
    )
    pinned = {t.name: t.object_uuid for t in bundle.snapshot.tables}
    return {name: status or "NOT_GRANTED" for name, uid, status in rows if pinned.get(name) == uid}


def allowed_tables(session: Session, actor: Principal, bundle: ReleaseBundle) -> frozenset[str]:
    return frozenset(
        name
        for name, status in personal_status(session, actor, bundle).items()
        if status == "APPROVED"
    )


def _lock_actor(session: Session, actor: Principal) -> None:
    """Bind this write to the authenticated identity for the whole transaction."""
    # HTTP authentication committed in a separate session. FOR SHARE allows
    # concurrent decisions but blocks a role change or disable until commit.
    current = session.scalar(
        select(PrincipalRecord.id)
        .filter_by(
            id=actor.principal_id,
            user_id=actor.user_id,
            tenant_id=actor.tenant_id,
            role=actor.role,
            active=True,
        )
        .with_for_update(read=True)
    )
    if current is None:
        raise AppError("FORBIDDEN", "身份或权限已变更，请重新认证", 403)


def apply(
    session: Session, actor: Principal, bundle: ReleaseBundle, name: str, reason: str
) -> TableAccessRequest:
    _lock_actor(session, actor)
    requested = bundle.snapshot.table(name)
    uid = _lock_live_table(session, bundle.datasource_id, name)
    if uid is None or requested is None or requested.name != name or requested.object_uuid != uid:
        raise AppError("NOT_FOUND", "当前版本无此表", 404)
    # Concurrent clients race on the partial unique index, never on a read-then-insert.
    row: TableAccessRequest | None = session.scalar(
        insert(TableAccessRequest)
        .values(
            principal_id=actor.principal_id,
            tenant_id=actor.tenant_id,
            datasource_id=bundle.datasource_id,
            table_name=name,
            table_uuid=uid,
            status="PENDING",
            reason=reason,
        )
        .on_conflict_do_nothing()
        .returning(TableAccessRequest)
    )
    if row is None:
        raise AppError("ACCESS_CONFLICT", "该表已申请或已授权", 409)
    return row


def decide(
    session: Session, actor: Principal, source: str, request_id: int, action: Action, reason: str
) -> TableAccessRequest:
    if actor.role != "admin":
        raise AppError("FORBIDDEN", "需要管理员权限", 403)
    _lock_actor(session, actor)
    row = session.scalar(
        select(TableAccessRequest)
        .filter_by(id=request_id, tenant_id=actor.tenant_id, datasource_id=source)
        .with_for_update()
        # The session may still hold a PENDING instance from before another
        # reviewer committed. Refresh it from the row we actually locked.
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise AppError("NOT_FOUND", "申请不存在", 404)
    if row.principal_id == actor.principal_id:
        raise AppError("FORBIDDEN", "请由其他管理员处理本人申请", 403)
    expected = "APPROVED" if action == "REVOKE" else "PENDING"
    if row.status != expected:
        raise AppError("ACCESS_CONFLICT", "申请状态已变更", 409)
    now = datetime.now(UTC)
    if action == "REVOKE":
        # Keep the original approval evidence even after revocation.
        row.status = "REVOKED"
        row.revoked_by, row.revoke_reason, row.revoked_at = actor.principal_id, reason, now
        return row
    if action == "APPROVE":
        active = session.scalar(
            select(PrincipalRecord.id)
            .filter_by(id=row.principal_id, tenant_id=actor.tenant_id, active=True)
            .with_for_update(read=True)
        )
        if not active or _lock_live_table(session, source, row.table_name) != row.table_uuid:
            raise AppError("ACCESS_CONFLICT", "申请人或表已失效", 409)
    row.status = "APPROVED" if action == "APPROVE" else "DENIED"
    row.reviewed_by, row.review_reason, row.reviewed_at = actor.principal_id, reason, now
    return row
