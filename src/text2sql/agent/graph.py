"""Product graph for one question bound to an authenticated release context."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from time import monotonic
from typing import Literal, Protocol, TypedDict, cast

from langgraph.graph import END, START, StateGraph

from text2sql.agent.entities import EntityResolver
from text2sql.agent.nodes.execute import execute_compiled
from text2sql.agent.nodes.plan import plan_with_repair
from text2sql.agent.repair import RepairBudget
from text2sql.agent.results import ResultReport, describe_result
from text2sql.agent.sampling import sample
from text2sql.agent.visibility import TableScope
from text2sql.clarify.ambiguity import Clarification, clarify, clarify_plan
from text2sql.conversation.adjustments import Adjustment, suggest
from text2sql.core.errors import AGENT_DEADLINE_EXCEEDED, INTERNAL_ERROR, OUT_OF_COVERAGE, AppError
from text2sql.db.system import session_scope
from text2sql.execution.errors import GatewayError
from text2sql.execution.gateway import CheckResult, ExecutionResult, Gateway
from text2sql.llm.base import Attempt, LLMProvider, QueryBudget
from text2sql.planner.context import CompileContext, Compiled, PlanFailed, Unsupported
from text2sql.planner.query_ir import QueryIR
from text2sql.retrieval.keyword import RetrievalResult, retrieve
from text2sql.security.principals import Principal


class WorkflowState(TypedDict, total=False):
    status: Literal["running", "rejected", "failed", "needs_clarification", "completed"]
    retrieval: RetrievalResult
    adjustments: list[Adjustment]
    agreement: float
    ir: QueryIR
    compiled: Compiled
    clarification: Clarification
    execution: ExecutionResult
    preview: CheckResult
    report: ResultReport
    warnings: tuple[str, ...]
    error: AppError


@dataclass(frozen=True)
class NodeEvent:
    node: str
    started_at: datetime
    elapsed_ms: int
    attempts: tuple[Attempt, ...]
    error_category: str | None
    repair_category: str | None


class _Node(Protocol):
    def __call__(self, state: WorkflowState) -> WorkflowState: ...


def _abstain() -> AppError:
    return AppError(OUT_OF_COVERAGE, "当前数据和指标定义无法回答该问题", 422)


def run_workflow(
    ctx: CompileContext,
    provider: LLMProvider,
    gateway: Gateway,
    principal: Principal,
    query_id: str,
    question: str,
    *,
    permitted_tables: frozenset[str] | None = None,
    prepare: Callable[[CompileContext], QueryIR | None] | None = None,
    initial_ir: QueryIR | None = None,
    manual_action: bool = False,
    auto_execute: bool = True,
    observe: Callable[[NodeEvent], None] | None = None,
) -> WorkflowState:
    """Keep query resources in a per-invocation closure, never in graph state."""
    budget: QueryBudget = provider.budget
    # A button click must not trigger a model rewrite or a remote explanation.
    repairs = RepairBudget(limit=0) if manual_action else RepairBudget()
    scope = TableScope(ctx.bundle, permitted_tables) if permitted_tables is not None else None
    if scope and not scope.tables:
        return {
            "status": "rejected",
            "error": GatewayError("TABLE_ACCESS_REQUIRED", "PERMISSION", "请申请表权限"),
        }
    if scope:
        ctx = replace(ctx, bundle=scope.project(ctx.bundle))

    def lookup(state: WorkflowState) -> WorkflowState:
        with session_scope() as session:
            evidence = retrieve(
                question,
                ctx.bundle,
                ctx.stale,
                tenant_key=str(principal.tenant_id),
                session=session,
            )
        return {"retrieval": evidence}

    def understand(state: WorkflowState) -> WorkflowState:
        with session_scope() as session:
            resolver = EntityResolver(
                ctx,
                session,
                gateway,
                principal,
                query_id,
                question,
                deadline_monotonic=budget.deadline,
            )
            batch = sample(
                provider, ctx, question, state["retrieval"], entities=resolver, scope=scope
            )
        if batch.intent == "REJECT":
            raise AppError("INTENT_REJECTED", "仅支持只读分析查询", 403)
        if not batch.selection:
            raise _abstain()
        vote = batch.selection
        chosen = batch.resolutions[vote.index]
        if not chosen:
            raise _abstain()
        update: WorkflowState = {
            "ir": chosen.ir,
            "agreement": vote.agreement,
            "warnings": chosen.warnings + ((vote.warning,) if vote.warning else ()),
        }
        if pending := clarify(ctx, batch):
            update["status"] = "needs_clarification"
            update["clarification"] = pending
        return update

    def plan(state: WorkflowState) -> WorkflowState:
        ir, outcome = plan_with_repair(state["ir"], ctx, question, provider, repairs, scope=scope)
        if isinstance(outcome, Unsupported):
            return {"ir": ir, "status": "failed", "error": _abstain()}
        if isinstance(outcome, PlanFailed):
            if pending := clarify_plan(ctx, ir, outcome):
                return {"ir": ir, "status": "needs_clarification", "clarification": pending}
            denied = next(
                (
                    e
                    for e in outcome.errors
                    if e.code in {"TENANT_KEY_FORBIDDEN", "SENSITIVE_COLUMN_FORBIDDEN"}
                ),
                None,
            )
            failure = denied or outcome.errors[0]
            return {
                "ir": ir,
                "status": "rejected" if denied else "failed",
                "error": AppError(failure.code, failure.message, 403 if denied else 422),
            }
        return {
            "ir": outcome.ir,
            "compiled": outcome,
            "adjustments": suggest(outcome.ir, ctx) if scope else [],
        }

    def execute(state: WorkflowState) -> WorkflowState:
        result = execute_compiled(
            state["compiled"],
            ctx,
            gateway,
            principal,
            query_id,
            auto_execute=auto_execute,
            deadline_monotonic=budget.deadline,
        )
        if isinstance(result, CheckResult):
            return {"preview": result, "status": "completed"}
        return {"execution": result}

    def explain(state: WorkflowState) -> WorkflowState:
        report = describe_result(
            state["execution"],
            state["compiled"].query,
            state["ir"],
            ctx.bundle,
            provider=None if manual_action else provider,
        )
        return {
            "status": "completed",
            "report": report,
            "warnings": state.get("warnings", ()) + report.warnings,
        }

    def guarded(name: str, operation: Callable[[WorkflowState], WorkflowState]) -> _Node:
        def invoke(state: WorkflowState) -> WorkflowState:
            started_at = datetime.now(UTC)
            started = monotonic()
            before = len(budget.attempts)
            claims = len(repairs.categories)
            try:
                if budget.remaining() <= 0:
                    raise AppError(AGENT_DEADLINE_EXCEEDED, "查询已超时", 504)
                update = operation(state)
            except AppError as exc:
                update = {
                    "status": "rejected" if exc.status_code == 403 else "failed",
                    "error": exc,
                }
            except Exception:
                # Never expose driver text, prompts or raw model responses.
                update = {
                    "status": "failed",
                    "error": AppError(INTERNAL_ERROR, "查询处理失败", 500),
                }
            # A node can finish after its deadline even when the driver
            # returns successfully. Never release a late preview or result.
            if budget.remaining() <= 0:
                update = {
                    "status": "failed",
                    "error": AppError(AGENT_DEADLINE_EXCEEDED, "查询已超时", 504),
                }
            if observe:
                error = update.get("error")
                observe(
                    NodeEvent(
                        name,
                        started_at,
                        round((monotonic() - started) * 1000),
                        tuple(budget.attempts[before:]),
                        error.code if error else None,
                        repairs.categories[-1] if len(repairs.categories) > claims else None,
                    )
                )
            return update

        return invoke

    # Every terminal edge skips all downstream operations. In particular,
    # neither an unsupported plan nor a preview can reach result explanation.
    graph = StateGraph(WorkflowState)
    steps = [("plan", plan), ("execute", execute), ("explain", explain)]
    initial: WorkflowState = {"status": "running"}
    if prepare is not None:
        prepare_turn = prepare

        def edit(state: WorkflowState) -> WorkflowState:
            proposal = prepare_turn(ctx)
            return {"ir": proposal} if proposal is not None else {}

        prepared = guarded("edit_ir", edit)(initial)
        if "error" in prepared:
            return prepared
        initial_ir = prepared.get("ir")
    if initial_ir is None:
        steps = [("retrieve", lookup), ("understand", understand), *steps]
    else:
        initial["ir"] = initial_ir
    graph.add_edge(START, steps[0][0])
    for name, operation in steps:
        graph.add_node(name, guarded(name, operation))
    for (name, _), (following, _) in zip(steps, steps[1:], strict=False):
        graph.add_conditional_edges(name, _route, {True: following, False: END})
    graph.add_edge("explain", END)
    return cast(WorkflowState, graph.compile().invoke(initial))


def _route(state: WorkflowState) -> bool:
    return state["status"] == "running"
