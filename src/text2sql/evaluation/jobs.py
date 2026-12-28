"""Queue adapter. Jobs refer to local fixtures and never carry SQL or credentials."""

from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from text2sql.evaluation.dataset import Target
from text2sql.evaluation.predictors.agent import AgentPredictor
from text2sql.evaluation.predictors.gold_ir import GoldIrPredictor
from text2sql.evaluation.runner import run
from text2sql.jobs.queue import NonRetryableJobError
from text2sql.jobs.worker import register
from text2sql.metadata.jobs import protect_database_errors

type PredictorName = Literal["gold_sql", "gold_ir", "agent"]


class RunPayload(BaseModel, extra="forbid", strict=True, str_strip_whitespace=True):
    predictor: PredictorName
    target: Target
    release_id: int = Field(gt=0)
    requested_by: str = Field(min_length=1, max_length=128)


@register("evaluation.run")
def handle_run(payload: dict[str, Any]) -> None:
    try:
        request = RunPayload.model_validate(payload)
    except ValidationError:
        raise NonRetryableJobError("invalid evaluation.run payload") from None
    with protect_database_errors():
        if request.predictor in ("agent", "gold_ir"):
            run(
                target=request.target,
                release_id=request.release_id,
                requested_by=request.requested_by,
                predictor=AgentPredictor() if request.predictor == "agent" else GoldIrPredictor(),
            )
        else:
            run(
                target=request.target,
                release_id=request.release_id,
                requested_by=request.requested_by,
            )
