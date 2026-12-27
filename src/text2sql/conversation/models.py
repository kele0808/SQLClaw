"""Conversation membership and append cursor. No role or authorization is cached."""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from text2sql.db.models.base import Base


class Conversation(Base):
    __tablename__ = "conversation"

    conversation_id: Mapped[str] = mapped_column(sa.String(40), primary_key=True)
    principal_id: Mapped[int] = mapped_column(sa.BigInteger)
    tenant_id: Mapped[int]
    datasource_id: Mapped[str] = mapped_column(sa.String(64))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    last_query_id: Mapped[str] = mapped_column(sa.String(40))
