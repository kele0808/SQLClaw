"""Compile a selected IR, retaining the last proposal for diagnostics."""

from text2sql.agent.repair import RepairBudget, repair_ir
from text2sql.agent.visibility import TableScope
from text2sql.llm.base import LLMProvider
from text2sql.planner.context import CompileContext, CompileOutcome, PlanFailed
from text2sql.planner.query_ir import QueryIR
from text2sql.sql.generator.compiler import compile_ir


def plan_with_repair(
    ir: QueryIR,
    ctx: CompileContext,
    question: str,
    provider: LLMProvider,
    budget: RepairBudget,
    *,
    scope: TableScope | None = None,
) -> tuple[QueryIR, CompileOutcome]:
    """A repaired proposal has exactly the same authority as the original."""
    while True:
        if scope:
            scope.check(ir)
        outcome = compile_ir(ir, ctx)
        if not isinstance(outcome, PlanFailed):
            return ir, outcome
        repaired = repair_ir(provider, budget, question, ir, outcome)
        if repaired is None:
            return ir, outcome
        # The model can introduce a new ambiguity or unsupported operation.
        # Return those outcomes to routing instead of inferring an executable plan.
        ir = repaired
