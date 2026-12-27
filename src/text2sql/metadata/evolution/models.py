"""Derived schema events and the administrator's explicit rename history."""

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from text2sql.db.models.base import Base
from text2sql.metadata.evolution.diff import Target


class MetadataChangeEvent(Base):
    __tablename__ = "metadata_change_event"
    __table_args__ = (
        sa.Index("ix_change_pair", "datasource_id", "from_snapshot_id", "to_snapshot_id"),
    )
    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    datasource_id: Mapped[str] = mapped_column(
        sa.String(64), sa.ForeignKey("metadata_datasource.datasource_id")
    )
    from_snapshot_id: Mapped[int] = mapped_column(
        sa.BigInteger, sa.ForeignKey("metadata_snapshot.id")
    )
    to_snapshot_id: Mapped[int] = mapped_column(
        sa.BigInteger, sa.ForeignKey("metadata_snapshot.id")
    )
    kind: Mapped[str] = mapped_column(sa.String(48))
    object_type: Mapped[Target] = mapped_column(sa.String(16))
    object_key: Mapped[str] = mapped_column(sa.String(300))
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    superseded: Mapped[bool] = mapped_column(server_default=sa.false())
    breaking: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    trace_id: Mapped[str | None] = mapped_column(sa.String(64))


class MetadataRenameMapping(Base):
    __tablename__ = "metadata_rename_mapping"
    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    datasource_id: Mapped[str] = mapped_column(
        sa.String(64), sa.ForeignKey("metadata_datasource.datasource_id")
    )
    object_type: Mapped[Target] = mapped_column(sa.String(16))
    from_snapshot_id: Mapped[int] = mapped_column(sa.ForeignKey("metadata_snapshot.id"))
    to_snapshot_id: Mapped[int] = mapped_column(sa.ForeignKey("metadata_snapshot.id"))
    old_key: Mapped[str] = mapped_column(sa.String(300))
    new_key: Mapped[str] = mapped_column(sa.String(300))
    created_by: Mapped[str] = mapped_column(sa.String(128))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
