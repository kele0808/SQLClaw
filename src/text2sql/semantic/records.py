"""Serialized semantic definitions referenced by a release."""

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from text2sql.db.models.base import Base


class SemanticVersion(Base):
    __tablename__ = "semantic_version"
    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    datasource_id: Mapped[str] = mapped_column(sa.String(64))
    snapshot_id: Mapped[int] = mapped_column(sa.BigInteger, sa.ForeignKey("metadata_snapshot.id"))
    join_graph_version_id: Mapped[int] = mapped_column(
        sa.BigInteger, sa.ForeignKey("join_graph_version.id")
    )
    model_name: Mapped[str] = mapped_column(sa.String(128))
    content_hash: Mapped[str] = mapped_column(sa.CHAR(64))
    git_commit: Mapped[str | None] = mapped_column(sa.String(40))
    definitions: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_by: Mapped[str] = mapped_column(sa.String(128))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    trace_id: Mapped[str | None] = mapped_column(sa.String(64))
    __table_args__ = (
        sa.UniqueConstraint(
            "datasource_id", "snapshot_id", "join_graph_version_id", "content_hash"
        ),
    )
