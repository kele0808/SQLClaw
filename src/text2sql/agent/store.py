"""Short, caller-owned transactions for query metadata and ordered trace events."""

import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import uuid4

from pydantic import TypeAdapter
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from text2sql.agent.records import QueryExecution, QueryTraceEvent
from text2sql.agent.results import ResultReport
from text2sql.clarify.ambiguity import Clarification
from text2sql.clarify.assumptions import render_label
from text2sql.core.errors import AppError
from text2sql.execution.gateway import CheckResult, ExecutionResult
from text2sql.llm.base import Attempt
from text2sql.planner.context import Compiled, MetricLineage
from text2sql.planner.query_ir import QueryIR
from text2sql.retrieval.keyword import RetrievalResult
from text2sql.security.principals import Principal

_logger = logging.getLogger(__name__)


def retrieval_evidence(retrieval: RetrievalResult) -> dict[str, list[str]]:
    """Project an explicit allowlist. New retrieval fields stay private by default."""
    return {
        "ranked_tables": list(retrieval.ranked_tables),
        "examples": list(retrieval.examples),
        "metrics": list(retrieval.metrics),
        "dimensions": list(retrieval.dimensions),
        "value_columns": sorted({v.column_key for v in retrieval.value_hits}),
    }


def begin_query(
    session: Session,
    principal: Principal,
    datasource_id: str,
    release_id: int | None,
    question: str,
    as_of: date,
    trace_id: str,
    *,
    auto_execute: bool,
) -> QueryExecution:
    """Commit this record before the first remote call, including context failures."""
    query = QueryExecution(
        query_id="q_" + uuid4().hex,
        principal_id=principal.principal_id,
        tenant_id=principal.tenant_id,
        datasource_id=datasource_id,
        release_id=release_id,
        question=question,
        as_of=as_of,
        trace_id=trace_id,
        status="running",
        auto_execute=auto_execute,
    )
    session.add(query)
    session.flush()
    return query


def record_node(
    session: Session,
    query: QueryExecution,
    node: str,
    started_at: datetime,
    elapsed_ms: int,
    *,
    attempts: Sequence[Attempt] = (),
    model: str | None = None,
    error_category: str | None = None,
    repair_category: str | None = None,
) -> None:
    """Append once after all workers join, using the locked parent row.

    Each model attempt gets a separate event in completion order. A deterministic
    node gets one event without a model. Unknown usage stays NULL on an event
    and contributes no invented tokens to the totals.
    """
    if query.status != "running":
        raise ValueError("query is no longer running")
    previous = (
        session.scalar(
            select(func.max(QueryTraceEvent.seq)).where(QueryTraceEvent.query_id == query.query_id)
        )
        or 0
    )
    inputs = sum(a.input_tokens or 0 for a in attempts)
    outputs = sum(a.output_tokens or 0 for a in attempts)
    query.llm_calls += len(attempts)
    query.llm_input_tokens += inputs
    query.llm_output_tokens += outputs
    if repair_category:
        query.repair_count += 1
    for i, attempt in enumerate(attempts or (None,), 1):
        failure = attempt.error_category if attempt else None
        if i == max(1, len(attempts)):
            failure = failure or error_category
        session.add(
            QueryTraceEvent(
                query_id=query.query_id,
                trace_id=query.trace_id,
                seq=previous + i,
                node=node,
                status="error" if failure else "ok",
                started_at=attempt.started_at if attempt and attempt.started_at else started_at,
                elapsed_ms=attempt.latency_ms if attempt else elapsed_ms,
                llm_task=attempt.task if attempt else None,
                llm_model=model if attempt else None,
                input_tokens=attempt.input_tokens if attempt else None,
                output_tokens=attempt.output_tokens if attempt else None,
                error_category=failure,
                detail={"repair_category": repair_category} if repair_category else {},
            )
        )
    session.flush()
    _logger.info(
        "agent_node",
        extra={
            "trace_id": query.trace_id,
            "node": node,
            "elapsed_ms": elapsed_ms,
            "release_id": query.release_id,
            "plan_mode": query.plan_mode,
            "input_tokens": inputs,
            "output_tokens": outputs,
            "error_category": error_category,
        },
    )


def lock_running_query(session: Session, query_id: str) -> QueryExecution:
    """Lock only during persistence. Never hold the lock during a model or SQL call."""
    # Refresh the identity map too. A previous transaction may have increased
    # counters or finished the query while this writer waited for its lock.
    query = session.get(QueryExecution, query_id, with_for_update=True, populate_existing=True)
    if query is None or query.status != "running":
        raise ValueError("query is missing or no longer running")
    return query


def _finish(query: QueryExecution, status: str, elapsed_ms: int) -> None:
    if query.status != "running":
        raise ValueError("query is no longer running")
    query.elapsed_ms = elapsed_ms
    query.finished_at = datetime.now(UTC)
    query.status = status


def _store_ir(query: QueryExecution, ir: QueryIR) -> None:
    query.ir = ir.model_dump(mode="json")
    query.plan_mode = ir.plan_mode
    query.fallback_reason = (
        ir.fallback.reason if ir.plan_mode == "FALLBACK_SQL" and ir.fallback else None
    )
    query.assumptions = [item.model_dump(mode="json") for item in ir.assumptions]


def _store_evidence(
    query: QueryExecution, ir: QueryIR, lineage: tuple[MetricLineage, ...], elapsed_ms: int
) -> None:
    # A dimension-only projection can have no metric lineage. Check all
    # available evidence against the query's release, including offset blocks.
    if query.release_id is None or any(
        item.metadata_release_id != query.release_id for item in lineage
    ):
        raise ValueError("lineage belongs to another release")
    _finish(query, "completed", elapsed_ms)
    _store_ir(query, ir)
    query.lineage = TypeAdapter(list[MetricLineage]).dump_python(list(lineage), mode="json")


def complete_preview(
    query: QueryExecution, compiled: Compiled, checked: CheckResult, *, elapsed_ms: int
) -> None:
    """A cost preview has no row count, even if its eventual query would return zero."""
    if query.auto_execute:
        raise ValueError("expected a preview")
    _store_evidence(query, compiled.ir, compiled.query.lineage, elapsed_ms)
    query.sql = checked.validated.sql
    query.assumption_label = render_label(
        compiled.query.assumptions, compiled.ir, compiled.query.lineage
    )
    query.warnings = list(checked.warnings)


def fail_query(
    query: QueryExecution,
    error: AppError,
    *,
    elapsed_ms: int,
    rejected: bool = False,
    ir: QueryIR | None = None,
) -> None:
    _finish(query, "rejected" if rejected else "failed", elapsed_ms)
    query.error_code = error.code
    query.error_message = error.message
    if ir is not None:
        _store_ir(query, ir)


def request_clarification(
    query: QueryExecution, clarification: Clarification, *, elapsed_ms: int
) -> None:
    _finish(query, "needs_clarification", elapsed_ms)
    _store_ir(query, clarification.pending_ir)
    query.clarification = clarification.model_dump(mode="json")


def complete_query(
    query: QueryExecution,
    ir: QueryIR,
    result: ExecutionResult,
    report: ResultReport,
    *,
    elapsed_ms: int,
) -> None:
    """Project a completed execution onto its parent inside the final transaction.

    Do not serialize the entire report or gateway response. Both rows and a
    generated explanation can reproduce business values. Only the deterministic
    assumption label and the declared evidence belong in the system database.
    """
    if not query.auto_execute:
        raise ValueError("query does not accept an execution result")
    _store_evidence(query, ir, report.lineage, elapsed_ms)
    query.sql = result.executed_sql
    query.assumption_label = report.label
    query.warnings = list(report.warnings)
    query.row_count = result.row_count
    query.truncated = result.truncated
