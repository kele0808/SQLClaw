"""Compile repository-owned IR annotations against the pinned release."""

from pydantic import ValidationError

from text2sql.db.system import session_scope
from text2sql.evaluation.predictors.base import EvalItem, Prediction, RunContext
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, PlanFailed, Unsupported
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import load_bundle
from text2sql.sql.generator.compiler import compile_ir


class GoldIrPredictor:
    name = "gold_ir"

    def predict(self, item: EvalItem, ctx: RunContext) -> Prediction:
        if not item.question.expected_ir:
            return Prediction("SKIPPED")
        try:
            ir = QueryIR.model_validate(item.question.expected_ir)
        except ValidationError:
            return Prediction("ERROR", error_category="INVALID_GOLD_IR")
        with session_scope() as session:
            bundle = load_bundle(session, ctx.release_id)
        outcome = compile_ir(ir, CompileContext(bundle, StaleSet(frozenset()), ctx.as_of, 1000))
        if isinstance(outcome, PlanFailed):
            return Prediction("ERROR", error_category=outcome.errors[0].code)
        if isinstance(outcome, Unsupported):
            return Prediction("SKIPPED", error_category=outcome.reason)
        assumptions = tuple(a.value for a in outcome.query.assumptions)
        return Prediction(
            "ANSWER",
            sql=outcome.query.sql,
            ir=outcome.ir.model_dump(mode="json"),
            plan_mode="IR",
            assumptions=assumptions,
            assumption_label="，".join(assumptions) or None,
        )
