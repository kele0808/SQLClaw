"""Self-check only. This predictor knows each reference answer by construction."""

from text2sql.evaluation.predictors.base import EvalItem, Prediction, RunContext


class GoldSqlPredictor:
    name = "gold_sql"

    def predict(self, item: EvalItem, ctx: RunContext) -> Prediction:
        q = item.question
        return Prediction(
            q.expected_behavior,
            sql=q.sql_for(item.target),
            clarification_type=q.expected_clarification,
            assumption_label=q.notes,
        )
