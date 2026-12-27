"""Persistent API key identities. Raw keys are never stored."""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from text2sql.db.models.base import Base


class PrincipalRecord(Base):
    __tablename__ = "principal"
    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    user_id: Mapped[str] = mapped_column(sa.String(128), unique=True)
    display_name: Mapped[str] = mapped_column(sa.String(128))
    tenant_id: Mapped[int] = mapped_column(sa.Integer)
    role: Mapped[str] = mapped_column(sa.String(16))
    api_key_hash: Mapped[str] = mapped_column(sa.CHAR(64), unique=True)
    active: Mapped[bool] = mapped_column(sa.Boolean, server_default=sa.true())
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    last_used_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class TableAccessRequest(Base):
    """Each approval is the grant itself, so revocation cannot leave a stale copy."""

    __tablename__ = "table_access_request"
    __table_args__ = (
        sa.CheckConstraint("status IN ('PENDING','APPROVED','DENIED','REVOKED')", name="status"),
        sa.CheckConstraint(
            "reviewed_by <> principal_id AND revoked_by <> principal_id", name="independent_review"
        ),
        sa.Index(
            "uq_open_table_request",
            "principal_id",
            "tenant_id",
            "datasource_id",
            "table_uuid",
            unique=True,
            postgresql_where=sa.text("status IN ('PENDING','APPROVED')"),
        ),
        sa.Index("ix_table_review", "tenant_id", "datasource_id", "id"),
    )

    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    principal_id: Mapped[int] = mapped_column(sa.ForeignKey("principal.id"))
    tenant_id: Mapped[int]
    datasource_id: Mapped[str] = mapped_column(sa.String(64))
    table_uuid: Mapped[UUID] = mapped_column(sa.ForeignKey("metadata_object_identity.object_uuid"))
    table_name: Mapped[str] = mapped_column(sa.String(300))
    status: Mapped[str] = mapped_column(sa.String(16))
    reason: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    reviewed_by: Mapped[int | None] = mapped_column(sa.ForeignKey("principal.id"))
    review_reason: Mapped[str | None]
    reviewed_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    revoked_by: Mapped[int | None] = mapped_column(sa.ForeignKey("principal.id"))
    revoke_reason: Mapped[str | None]
    revoked_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
