"""Validate follow-up actions before loading any prior query."""

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from text2sql.agent.service import QueryOptions
from text2sql.planner.ir_edit import IREditOp, SetJoinRole, SetTimeField, SetTimeRange


class ContinueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str | None = Field(default=None, min_length=1, max_length=1000)
    option_id: str | None = Field(default=None, min_length=1, max_length=64)
    accept_default: StrictBool = False
    edits: list[IREditOp] | None = Field(default=None, min_length=1)
    options: QueryOptions = Field(default_factory=QueryOptions)

    @model_validator(mode="after")
    def check_action(self) -> Self:
        if (
            sum(
                (
                    self.message is not None,
                    self.option_id is not None,
                    self.accept_default,
                    self.edits is not None,
                )
            )
            != 1
        ):
            raise ValueError("choose exactly one follow-up action")
        # UI requests may adjust a default. All other operations require
        # trusted stored options or a newly validated edit decision.
        if any(
            not isinstance(op, (SetJoinRole, SetTimeField, SetTimeRange)) for op in self.edits or ()
        ):
            raise ValueError("unsupported adjustment")
        return self
