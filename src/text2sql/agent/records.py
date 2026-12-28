"""Query metadata and execution traces. Returned business rows have no column."""

from datetime import date, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from text2sql.conversation.models import Conversation
from text2sql.db.models.base import Base


class QueryExecution(Base):
    __tablename__ = "query_execution"
    query_id: Mapped[str] = mapped_column(sa.String(40), primary_key=True)
    conversation_id: Mapped[str | None] = mapped_column(sa.ForeignKey(Conversation.conversation_id))
    explain_sql: Mapped[bool] = mapped_column(default=True, server_default=sa.false())
    parent_query_id: Mapped[str | None] = mapped_column(sa.String(40))
    has_edits: Mapped[bool | None]
    used_draft: Mapped[bool | None]
    turn_index: Mapped[int] = mapped_column(default=0, server_default="0")
    principal_id: Mapped[int] = mapped_column(sa.BigInteger)
    tenant_id: Mapped[int]
    datasource_id: Mapped[str] = mapped_column(sa.String(64))
    release_id: Mapped[int | None] = mapped_column(sa.BigInteger)
    question: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[str] = mapped_column(sa.String(24))
    plan_mode: Mapped[str | None] = mapped_column(sa.String(16))
    fallback_reason: Mapped[str | None] = mapped_column(sa.String(64))
    ir: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    sql: Mapped[str | None] = mapped_column(sa.Text)
    assumptions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    assumption_label: Mapped[str | None] = mapped_column(sa.Text)
    warnings: Mapped[list[str]] = mapped_column(JSONB, default=list)
    clarification: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    lineage: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)
    row_count: Mapped[int | None]
    truncated: Mapped[bool] = mapped_column(default=False)
    error_code: Mapped[str | None] = mapped_column(sa.String(64))
    error_message: Mapped[str | None] = mapped_column(sa.Text)
    repair_count: Mapped[int] = mapped_column(default=0)
    llm_input_tokens: Mapped[int] = mapped_column(default=0)
    llm_output_tokens: Mapped[int] = mapped_column(default=0)
    llm_calls: Mapped[int] = mapped_column(default=0)
    candidate_agreement: Mapped[float | None] = mapped_column(sa.REAL)
    retrieval: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    elapsed_ms: Mapped[int] = mapped_column(default=0)
    as_of: Mapped[date]
    auto_execute: Mapped[bool]
    trace_id: Mapped[str] = mapped_column(sa.String(64))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class QueryTraceEvent(Base):
    __tablename__ = "query_trace_event"
    __table_args__ = (sa.UniqueConstraint("query_id", "seq"),)
    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    query_id: Mapped[str] = mapped_column(sa.ForeignKey("query_execution.query_id"))
    trace_id: Mapped[str] = mapped_column(sa.String(64))
    seq: Mapped[int]
    node: Mapped[str] = mapped_column(sa.String(64))
    status: Mapped[str] = mapped_column(sa.String(16))
    started_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))
    elapsed_ms: Mapped[int]
    llm_task: Mapped[str | None] = mapped_column(sa.String(32))
    llm_model: Mapped[str | None] = mapped_column(sa.Text)
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    error_category: Mapped[str | None] = mapped_column(sa.String(64))
    detail: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
