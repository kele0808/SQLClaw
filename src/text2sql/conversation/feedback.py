"""Feedback on a specific query, linked to its owner through the query."""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from text2sql.db.models.base import Base


class QueryFeedback(Base):
    __tablename__ = "query_feedback"
    __table_args__ = (sa.CheckConstraint("rating IN ('up','down')", name="rating"),)

    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    query_id: Mapped[str] = mapped_column(sa.ForeignKey("query_execution.query_id"))
    rating: Mapped[str] = mapped_column(sa.String(4))
    comment: Mapped[str | None] = mapped_column(sa.String(500))
    trace_id: Mapped[str] = mapped_column(sa.String(64))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
