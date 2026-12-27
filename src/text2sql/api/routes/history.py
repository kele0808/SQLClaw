"""Explicit projections keep driver text, prompts and retrieval evidence private."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from text2sql.agent.records import QueryExecution, QueryTraceEvent
from text2sql.agent.service import ExecutionInfo
from text2sql.api.auth import get_principal
from text2sql.clarify.ambiguity import Clarification
from text2sql.conversation.feedback import QueryFeedback
from text2sql.conversation.visibility import require_query_access
from text2sql.core.config import get_settings
from text2sql.core.errors import NOT_FOUND, AppError
from text2sql.db.system import session_scope
from text2sql.observability.trace_context import get_trace_id
from text2sql.planner.context import MetricLineage
from text2sql.security.audit import QueryAudit
from text2sql.security.principals import Principal

router = APIRouter(tags=["history"])
User = Annotated[Principal, Depends(get_principal)]


class History(BaseModel):
    query_id: str
    conversation_id: str | None
    parent_query_id: str | None
    turn_index: int
    status: str
    metadata_release_id: int | None
    plan_mode: str | None
    certified: bool
    trace_id: str
    sql: str | None
    assumptions: list[str]
    assumption_label: str | None
    warnings: list[str]
    lineage: list[MetricLineage]
    clarification: Clarification | None
    execution: ExecutionInfo | None
    error_code: str | None
    data: list[object] = []
    data_available: Literal[False] = False


class Event(BaseModel, from_attributes=True):
    seq: int
    node: str
    status: str
    elapsed_ms: int
    llm_task: str | None
    input_tokens: int | None
    output_tokens: int | None
    error_category: str | None


class Audit(BaseModel, from_attributes=True):
    action: str
    outcome: str
    elapsed_ms: int
    row_count: int | None
    error_category: str | None


class Trace(BaseModel):
    query_id: str
    trace_id: str
    events: list[Event]
    audits: list[Audit]


class Feedback(BaseModel, extra="forbid"):
    query_id: str = Field(min_length=1, max_length=40)
    rating: Literal["up", "down"]
    comment: str | None = Field(default=None, max_length=500)


def _lookup(
    session: Session, actor: Principal, query_id: str, *, owner_only: bool = False
) -> QueryExecution:
    stmt = select(QueryExecution).filter_by(
        query_id=query_id, tenant_id=actor.tenant_id, datasource_id=get_settings().datasource_id
    )
    if owner_only or actor.role != "admin":
        stmt = stmt.filter_by(principal_id=actor.principal_id)
    row = session.scalar(stmt)
    if row is None:
        raise AppError(NOT_FOUND, "查询不存在", 404)
    if not owner_only:
        require_query_access(session, actor, row)
    return row


@router.get("/query/{query_id}")
def history(query_id: str, actor: User) -> History:
    with session_scope() as session:
        q = _lookup(session, actor, query_id)
        execution = None
        if q.row_count is not None:
            execution = ExecutionInfo(
                success=q.status == "completed",
                elapsed_ms=q.elapsed_ms,
                row_count=q.row_count,
                truncated=q.truncated,
            )
        return History.model_validate(
            dict(
                query_id=q.query_id,
                conversation_id=q.conversation_id,
                parent_query_id=q.parent_query_id,
                turn_index=q.turn_index,
                status=q.status,
                metadata_release_id=q.release_id,
                plan_mode=q.plan_mode,
                trace_id=q.trace_id,
                certified=q.status == "completed" and q.plan_mode == "IR",
                sql=q.sql if q.explain_sql and q.auto_execute else None,
                assumptions=[a["value"] for a in q.assumptions],
                assumption_label=q.assumption_label,
                warnings=q.warnings,
                lineage=q.lineage,
                clarification=q.clarification,
                execution=execution,
                error_code=q.error_code,
            )
        )


@router.get("/query/{query_id}/trace")
def trace(query_id: str, actor: User) -> Trace:
    with session_scope() as session:
        q = _lookup(session, actor, query_id)
        events = (
            select(QueryTraceEvent)
            .filter_by(query_id=query_id, trace_id=q.trace_id)
            .order_by(QueryTraceEvent.seq)
        )
        audits = (
            select(QueryAudit)
            .filter_by(
                query_id=query_id,
                trace_id=q.trace_id,
                tenant_id=q.tenant_id,
                principal_id=q.principal_id,
                datasource_id=q.datasource_id,
                release_id=q.release_id,
            )
            .order_by(QueryAudit.id)
        )
        return Trace(
            query_id=query_id,
            trace_id=q.trace_id,
            events=[Event.model_validate(e) for e in session.scalars(events)],
            audits=[Audit.model_validate(a) for a in session.scalars(audits)],
        )


@router.post("/feedback", status_code=201)
def feedback(body: Feedback, actor: User) -> dict[str, int]:
    with session_scope() as session:
        _lookup(session, actor, body.query_id, owner_only=True)
        saved = QueryFeedback(**body.model_dump(), trace_id=get_trace_id())
        session.add(saved)
        session.flush()
        return {"id": saved.id}
