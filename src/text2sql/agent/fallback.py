"""Abstain in product flows. Evaluate unsupported questions only on synthetic data."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from text2sql.agent.catalog import public_defaults
from text2sql.agent.repair import RepairBudget
from text2sql.core.errors import OUT_OF_COVERAGE, AppError
from text2sql.evaluation.fallback import EvaluationGateway
from text2sql.execution.errors import GatewayError
from text2sql.execution.gateway import ExecutionResult
from text2sql.llm.base import LLMProvider, LLMTask
from text2sql.llm.context_builder import build_messages
from text2sql.llm.prompts import load_prompt
from text2sql.llm.structured import call_structured
from text2sql.planner.context import CompileContext, Unsupported
from text2sql.planner.query_ir import Assumption, FallbackInfo
from text2sql.retrieval.keyword import RetrievalResult, semantic_available
from text2sql.retrieval.schema_summary import build_schema_summary
from text2sql.security.principals import Principal
from text2sql.sql.validator.pipeline import ExecutionRequest

_WARNING = "该查询未经结构化规划生成，口径未经认证"


class SqlProposal(BaseModel, extra="forbid"):
    sql: str = Field(min_length=1)
    summary: str


@dataclass(frozen=True)
class FallbackResult:
    result: ExecutionResult
    info: FallbackInfo
    assumptions: tuple[Assumption, ...]
    warnings: tuple[str, ...]
    certified: Literal[False] = False


def _scope(reason: Unsupported, ctx: CompileContext, retrieval: RetrievalResult) -> FallbackInfo:
    # Discard any model-authored allowlist. Only this question's retrieval
    # evidence and release graph can narrow the gateway's normal permissions.
    names = set(retrieval.ranked_tables[:8]) | set(retrieval.tables)
    tables = {
        t.name
        for t in ctx.bundle.snapshot.tables
        if t.name in names and not ctx.stale.is_stale("TABLE", t.name)
    }
    edges = [
        e.id
        for e in ctx.bundle.join_graph.without(ctx.stale).all_edges()
        if e.from_.table in tables and e.to.table in tables
    ]
    return FallbackInfo(
        reason=reason.reason,
        detail=reason.detail,
        allowed_tables=sorted(tables),
        allowed_join_edges=sorted(edges),
    )


def run_fallback(
    reason: Unsupported,
    provider: LLMProvider,
    ctx: CompileContext,
    question: str,
    retrieval: RetrievalResult,
    session: Session,
    principal: Principal,
    query_id: str,
    *,
    evaluation: EvaluationGateway | None = None,
    repairs: RepairBudget | None = None,
) -> FallbackResult:
    if evaluation is None:
        raise AppError(OUT_OF_COVERAGE, "当前数据和指标定义无法回答该问题", 422)
    evaluation.authorize(ctx.bundle, principal)
    info = _scope(reason, ctx, retrieval)
    if not info.allowed_tables:
        raise AppError(OUT_OF_COVERAGE, "未召回可用表", 422)
    model = ctx.bundle.semantic
    dialect = (
        "MySQL 5.7，不得使用 WITH 与窗口函数"
        if ctx.bundle.db_version[:2] == (5, 7)
        else "MySQL 8.0"
    )
    sections = {
        "schema": build_schema_summary(
            ctx.bundle, ctx.stale, level=3, tables=info.allowed_tables, session=session
        ),
        "metrics": "\n".join(
            f"{m.name} {m.display_name} {m.description}"
            for m in model.metrics()
            if m.name in retrieval.metrics
            and model.anchor_table(m.name) in info.allowed_tables
            and semantic_available(model, ctx.stale, ("METRIC", m.name))
        ),
        "defaults": public_defaults(ctx, set(info.allowed_tables)),
        "bounds": f"{dialect}，最多 {ctx.max_limit} 行。基准日 {ctx.as_of}，"
        "日期范围左闭右开，本月截至基准日。",
    }
    budget = repairs or RepairBudget()
    task: LLMTask = "fallback_sql"
    while True:
        messages = build_messages(
            task, instructions=load_prompt(task), data_sections=sections, question=question
        )
        proposal, _ = call_structured(
            provider,
            task,
            messages,
            SqlProposal,
            max_output_tokens=evaluation.settings.llm_max_output_tokens,
        )
        req = ExecutionRequest(
            proposal.sql,
            principal,
            ctx.bundle,
            ctx.stale,
            "FALLBACK_SQL",
            query_id,
            ctx.max_limit,
            frozenset(info.allowed_tables),
            frozenset(info.allowed_join_edges),
        )
        try:
            result = evaluation.execute(req)
            break
        except GatewayError as error:
            if not error.retryable or not budget.claim(error.category):
                raise
            task = "repair_sql"
            sections.update(sql=proposal.sql, error=error.safe_detail)
    warnings = [_WARNING]
    if reason.reason == "METRIC_NOT_DEFINED":
        warnings.append("口径由系统临时推断，未经业务定义")
    assumption = Assumption(type="FALLBACK_SQL", value=_WARNING, source=reason.reason)
    return FallbackResult(result, info, (assumption,), tuple(warnings))
