"""Authenticated, synchronous product queries with one release and trace per call."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, date, datetime
from time import monotonic
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

from text2sql.agent.graph import NodeEvent, WorkflowState, run_workflow
from text2sql.agent.records import QueryExecution
from text2sql.agent.store import (
    begin_query,
    complete_preview,
    complete_query,
    fail_query,
    lock_running_query,
    record_node,
    request_clarification,
    retrieval_evidence,
)
from text2sql.clarify.ambiguity import Clarification
from text2sql.conversation.adjustments import Adjustment
from text2sql.conversation.store import attach_turn
from text2sql.core.config import get_settings
from text2sql.core.errors import INTERNAL_ERROR, VALIDATION_ERROR, AppError
from text2sql.db.system import session_scope
from text2sql.execution.errors import GatewayError
from text2sql.execution.gateway import Gateway
from text2sql.llm.base import get_llm_provider
from text2sql.metadata.stale import load_open_stale
from text2sql.observability.trace_context import (
    get_trace_id,
    new_trace_id,
    reset_trace_id,
    set_trace_id,
)
from text2sql.planner.context import CompileContext, MetricLineage
from text2sql.planner.query_ir import QueryIR
from text2sql.planner.time_planner import business_today
from text2sql.release.bundle import load_active_bundle, load_bundle
from text2sql.security.access import allowed_tables
from text2sql.security.principals import Principal
from text2sql.semantic.catalog import SemanticModel

if TYPE_CHECKING:
    from text2sql.conversation.service import ContinueRequest


class QueryOptions(BaseModel, extra="forbid"):
    auto_execute: bool = True
    max_rows: int = Field(default_factory=lambda: min(100, get_settings().max_rows), ge=1)
    explain_sql: bool = True

    @field_validator("max_rows")
    @classmethod
    def within_budget(cls, value: int) -> int:
        if value > get_settings().max_rows:
            raise ValueError("row limit exceeds configured maximum")
        return value


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    datasource_id: str
    question: str = Field(min_length=1, max_length=1000)
    conversation_id: str | None = Field(default=None, min_length=1, max_length=40)
    options: QueryOptions = Field(default_factory=QueryOptions)


class ExecutionInfo(BaseModel):
    success: bool
    elapsed_ms: int
    row_count: int
    truncated: bool


class QueryError(BaseModel):
    code: str
    message: str


type TerminalStatus = Literal["completed", "needs_clarification", "rejected", "failed"]


class QueryResponse(BaseModel):
    adjustments: list[Adjustment] = []
    conversation_id: str | None = None
    query_id: str
    status: TerminalStatus
    metadata_release_id: int | None
    plan_mode: Literal["IR", "FALLBACK_SQL"] | None
    certified: bool
    sql: str | None
    execution: ExecutionInfo | None = None
    columns: list[str] = []
    data: list[list[Any]] = []
    explanation: str = ""
    assumptions: list[str] = []
    assumption_label: str | None = None
    warnings: list[str] = []
    lineage: list[MetricLineage] = []
    clarification: Clarification | None = None
    error: QueryError | None = None
    trace_id: str


def _finish(
    query: QueryExecution, state: WorkflowState, elapsed_ms: int, show_sql: bool
) -> QueryResponse:
    """Persist only terminal metadata. Data is added to the response after projection."""
    if "retrieval" in state:
        query.retrieval = retrieval_evidence(state["retrieval"])
    query.candidate_agreement = state.get("agreement")
    if error := state.get("error"):
        fail_query(
            query,
            error,
            elapsed_ms=elapsed_ms,
            rejected=state["status"] == "rejected",
            ir=state.get("ir"),
        )
    elif pending := state.get("clarification"):
        request_clarification(query, pending, elapsed_ms=elapsed_ms)
    elif preview := state.get("preview"):
        complete_preview(query, state["compiled"], preview, elapsed_ms=elapsed_ms)
    else:
        complete_query(
            query, state["ir"], state["execution"], state["report"], elapsed_ms=elapsed_ms
        )
    query.warnings = list(dict.fromkeys([*state.get("warnings", ()), *query.warnings]))
    response = QueryResponse(
        conversation_id=query.conversation_id,
        query_id=query.query_id,
        status=cast(TerminalStatus, query.status),
        metadata_release_id=query.release_id,
        plan_mode=cast(Literal["IR", "FALLBACK_SQL"] | None, query.plan_mode),
        certified=query.status == "completed" and query.plan_mode == "IR",
        sql=query.sql if show_sql else None,
        assumptions=[item["value"] for item in query.assumptions],
        assumption_label=query.assumption_label,
        warnings=query.warnings,
        clarification=state.get("clarification"),
        error=QueryError(code=error.code, message=error.message) if error else None,
        trace_id=query.trace_id,
    )
    if query.status == "completed":
        response.adjustments = state.get("adjustments", [])
        response.lineage = list(state["compiled"].query.lineage)
        if data := state.get("execution"):
            response.execution = ExecutionInfo(
                success=True,
                elapsed_ms=data.elapsed_ms,
                row_count=data.row_count,
                truncated=data.truncated,
            )
            response.columns = [c.name for c in data.columns]
            response.data = [list(row) for row in data.rows]
            response.explanation = state["report"].explanation
        else:
            response.explanation = "已完成查询预检，尚未执行取数。"
    return response


def run_query(
    request: QueryRequest,
    principal: Principal,
    *,
    as_of: date | None = None,
    release_id: int | None = None,
    initial_ir: QueryIR | None = None,
    parent_query_id: str | None = None,
    start_conversation: bool = False,
    followup: ContinueRequest | None = None,
    allow_distractor_release: bool = False,
    evaluation_fingerprint: str | None = None,
) -> QueryResponse:
    """Bind a caller's trace if supplied, restoring the previous context on every exit."""
    settings = get_settings()
    if request.datasource_id != settings.datasource_id:
        raise AppError(VALIDATION_ERROR, "数据源不匹配", 422)
    if (allow_distractor_release or evaluation_fingerprint is not None) and (
        settings.env == "prod"
        or release_id is None
        or principal != Principal(0, "eval", principal.tenant_id, "analyst")
    ):
        raise AppError("FORBIDDEN", "仅允许隔离合成评测", 403)
    trace = get_trace_id() or new_trace_id()
    token = set_trace_id(trace)
    try:
        return _run(
            request,
            principal,
            as_of or business_today(),
            release_id,
            initial_ir,
            parent_query_id,
            start_conversation,
            followup,
            trace,
            allow_distractor_release,
            evaluation_fingerprint,
        )
    except AppError:
        raise
    except Exception:
        # The system database may itself be unavailable, including while
        # committing a failure. Never return rows without terminal persistence.
        raise AppError(INTERNAL_ERROR, "查询记录不可用", 500) from None
    finally:
        reset_trace_id(token)


def _run(
    request: QueryRequest,
    principal: Principal,
    day: date,
    release_id: int | None,
    initial_ir: QueryIR | None,
    parent_query_id: str | None,
    start_conversation: bool,
    followup: ContinueRequest | None,
    trace: str,
    allow_distractor_release: bool,
    evaluation_fingerprint: str | None,
) -> QueryResponse:
    started = monotonic()
    started_at = datetime.now(UTC)
    options = request.options
    with session_scope() as session:
        query = begin_query(
            session,
            principal,
            request.datasource_id,
            None,
            request.question,
            day,
            trace,
            auto_execute=options.auto_execute,
        )
        query.explain_sql = options.explain_sql
        query.has_edits = bool(followup and followup.edits)
        parent = None
        if start_conversation or request.conversation_id is not None or parent_query_id is not None:
            parent = attach_turn(session, query, request.conversation_id, parent_query_id)
        query_id = query.query_id

    try:
        return _dispatch(
            request,
            principal,
            day,
            release_id,
            initial_ir,
            parent,
            followup,
            query_id,
            started,
            started_at,
            allow_distractor_release,
            evaluation_fingerprint,
        )
    except Exception:
        # The running record was committed independently. Roll back any
        # partial node update and finalize it in a fresh short transaction.
        error = AppError(INTERNAL_ERROR, "查询处理失败", 500)
        with session_scope() as session:
            query = lock_running_query(session, query_id)
            elapsed_ms = round((monotonic() - started) * 1000)
            record_node(
                session, query, "workflow", started_at, elapsed_ms, error_category=error.code
            )
            return _finish(query, {"status": "failed", "error": error}, elapsed_ms, False)


def _dispatch(
    request: QueryRequest,
    principal: Principal,
    day: date,
    release_id: int | None,
    initial_ir: QueryIR | None,
    parent: QueryExecution | None,
    followup: ContinueRequest | None,
    query_id: str,
    started: float,
    started_at: datetime,
    allow_distractor_release: bool,
    evaluation_fingerprint: str | None,
) -> QueryResponse:
    settings = get_settings()
    options = request.options

    def elapsed() -> int:
        return round((monotonic() - started) * 1000)

    # Resolve the pointer exactly once. Never hold a system database lock
    # across an LLM call, gateway EXPLAIN or tenant SELECT.
    try:
        with session_scope() as session:
            bundle = (
                load_active_bundle(session, request.datasource_id)
                if release_id is None
                else load_bundle(session, release_id)
            )
            if allow_distractor_release:
                if not re.fullmatch(
                    re.escape(request.datasource_id) + r"__d[1-9][0-9]*", bundle.datasource_id
                ):
                    raise AppError(VALIDATION_ERROR, "干扰表版本不匹配", 422)
                # Bind the normal gateway and value index to the real tenant.
                # Preserve the snapshot identity to suppress drift writes.
                bundle = replace(bundle, datasource_id=request.datasource_id)
            if bundle.datasource_id != request.datasource_id:
                raise AppError(VALIDATION_ERROR, "发布版本与数据源不匹配", 422)
            # The evaluator supplies the runner's pinned fingerprint internally.
            # Public QueryRequest has no switch for this isolated gateway.
            query = lock_running_query(session, query_id)
            query.release_id = bundle.release_id
            permitted = None
            if evaluation_fingerprint is None:
                permitted = allowed_tables(session, principal, bundle)
                if not permitted:
                    error = GatewayError("TABLE_ACCESS_REQUIRED", "PERMISSION", "请申请表权限")
                    record_node(
                        session,
                        query,
                        "load_context",
                        started_at,
                        elapsed(),
                        error_category=error.code,
                    )
                    return _finish(query, {"status": "rejected", "error": error}, elapsed(), False)
            ctx = CompileContext(
                bundle, load_open_stale(session, request.datasource_id), day, options.max_rows
            )
            record_node(session, query, "load_context", started_at, elapsed())
    except AppError as exc:
        with session_scope() as session:
            query = lock_running_query(session, query_id)
            record_node(
                session, query, "load_context", started_at, elapsed(), error_category=exc.code
            )
            return _finish(
                query,
                {"status": "rejected" if exc.status_code == 403 else "failed", "error": exc},
                elapsed(),
                False,
            )

    provider = get_llm_provider(settings)
    provider.budget.deadline = min(provider.budget.deadline, started + settings.agent_deadline_s)

    def observe(event: NodeEvent) -> None:
        with session_scope() as session:
            row = lock_running_query(session, query_id)
            record_node(
                session,
                row,
                event.node,
                event.started_at,
                event.elapsed_ms,
                attempts=event.attempts,
                model=provider.model,
                error_category=event.error_category,
                repair_category=event.repair_category,
            )

    def prepare(current: CompileContext) -> QueryIR | None:
        # The graph supplies its projected catalog. The edit task shares this
        # turn's deadline, provider budget and trace with normal understanding.
        from text2sql.conversation.edit_understanding import resolve_followup
        from text2sql.conversation.service import validate_parent

        if parent is None or followup is None:
            raise AppError(VALIDATION_ERROR, "缺少上一轮查询", 422)
        if parent.status in {"completed", "needs_clarification"}:
            validate_parent(
                parent, principal, current, synthetic=evaluation_fingerprint is not None
            )
        return resolve_followup(followup, parent, current, provider)

    gateway: Gateway
    if evaluation_fingerprint is not None:
        from text2sql.evaluation.fallback import SyntheticGateway

        gateway = SyntheticGateway(bundle, principal, evaluation_fingerprint)
    else:
        gateway = Gateway(settings)
    try:
        state = run_workflow(
            ctx,
            provider,
            gateway,
            principal,
            query_id,
            request.question,
            initial_ir=initial_ir,
            permitted_tables=permitted,
            prepare=prepare if followup is not None else None,
            manual_action=followup is not None and followup.message is None,
            auto_execute=options.auto_execute,
            observe=observe,
        )
    finally:
        gateway.close()
    with session_scope() as session:
        query = lock_running_query(session, query_id)
        if "execution" in state:
            query.used_draft = _uses_draft(state["ir"], bundle.semantic)
        return _finish(query, state, elapsed(), options.explain_sql)


def _uses_draft(ir: QueryIR, semantic: SemanticModel) -> bool:
    """Resolve planner evidence against this turn's definitions, never today's pointer."""
    if ir.plan_mode != "IR":
        return False
    # Most turns have no unverified definitions. Inspect only references
    # emitted by the planner instead of copying the entire catalog per turn.
    for item in ir.assumptions:
        if item.type == "METRIC_STATUS" and semantic.metric(item.source).status == "DRAFT":
            return True
        if item.type == "DEFINITION_STATUS":
            definition = semantic.enum(item.source) or semantic.dimension(item.source)
            if definition.status == "DRAFT":
                return True
    return False
