"""Durable gateway audit events, committed independently of business reads."""

import hashlib
from dataclasses import asdict
from datetime import datetime
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from text2sql.core.errors import AppError
from text2sql.db.models.base import Base
from text2sql.db.system import session_scope
from text2sql.execution.errors import GatewayError
from text2sql.execution.explain import ExplainSummary
from text2sql.observability.trace_context import get_trace_id, new_trace_id
from text2sql.sql.validator.pipeline import ExecutionRequest


class QueryAudit(Base):
    __tablename__ = "query_audit"
    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    trace_id: Mapped[str] = mapped_column(sa.String(64))
    query_id: Mapped[str] = mapped_column(sa.String(128))
    principal_id: Mapped[int] = mapped_column(sa.BigInteger)
    tenant_id: Mapped[int] = mapped_column(sa.Integer)
    datasource_id: Mapped[str] = mapped_column(sa.String(64))
    release_id: Mapped[int] = mapped_column(sa.BigInteger)
    plan_mode: Mapped[str] = mapped_column(sa.String(16))
    action: Mapped[str] = mapped_column(sa.String(16))
    sql_text: Mapped[str] = mapped_column(sa.Text)
    executed_sql: Mapped[str | None] = mapped_column(sa.Text)
    sql_hash: Mapped[str] = mapped_column(sa.CHAR(64))
    outcome: Mapped[str] = mapped_column(sa.String(16))
    stage: Mapped[str | None] = mapped_column(sa.String(16))
    error_category: Mapped[str | None] = mapped_column(sa.String(40))
    row_count: Mapped[int | None] = mapped_column(sa.Integer)
    truncated: Mapped[bool] = mapped_column(sa.Boolean)
    elapsed_ms: Mapped[int] = mapped_column(sa.Integer)
    explain: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )


def record_audit(
    req: ExecutionRequest,
    *,
    action: Literal["CHECK", "EXECUTE"],
    elapsed_ms: int,
    executed_sql: str | None = None,
    error: GatewayError | None = None,
    explain: ExplainSummary | None = None,
    row_count: int | None = None,
    truncated: bool = False,
) -> int:
    row = QueryAudit(
        trace_id=get_trace_id() or new_trace_id(),
        query_id=req.query_id,
        principal_id=req.principal.principal_id,
        tenant_id=req.principal.tenant_id,
        datasource_id=req.bundle.datasource_id,
        release_id=req.bundle.release_id,
        plan_mode=req.plan_mode,
        action=action,
        sql_text=req.sql,
        executed_sql=executed_sql,
        sql_hash=hashlib.sha256(req.sql.encode()).hexdigest(),
        outcome="OK" if error is None else "ERROR" if error.stage == "EXECUTION" else "REJECTED",
        stage=error.stage if error else None,
        error_category=error.category if error else None,
        row_count=row_count,
        truncated=truncated,
        elapsed_ms=elapsed_ms,
        explain=asdict(explain) if explain else None,
    )
    try:
        with session_scope() as session:
            session.add(row)
            session.flush()
            audit_id = row.id
        return audit_id
    except sa.exc.SQLAlchemyError:
        raise AppError("INTERNAL_ERROR", "审计记录写入失败", 500) from None
