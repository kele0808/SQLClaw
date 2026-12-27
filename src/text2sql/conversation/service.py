"""Validate follow-up actions before loading any prior query."""

from datetime import date
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from text2sql.agent.records import QueryExecution
from text2sql.agent.service import QueryOptions, QueryRequest, QueryResponse, run_query
from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.planner.context import CompileContext, PlanFailed
from text2sql.planner.ir_edit import IREditOp, SetJoinRole, SetTimeField, SetTimeRange
from text2sql.planner.planner import plan_query
from text2sql.planner.query_ir import QueryIR
from text2sql.security.principals import Principal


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


def validate_parent(
    parent: QueryExecution, principal: Principal, ctx: CompileContext, *, synthetic: bool
) -> None:
    """Validate the old plan before sending even its metadata to a model."""
    if not synthetic:
        from text2sql.conversation.visibility import require_query_access

        with session_scope() as session:
            require_query_access(session, principal, parent)
    if not parent.ir or parent.plan_mode != "IR":
        raise AppError("FOLLOWUP_UNAVAILABLE", "上一轮没有可调整的结构化查询，请重新提问", 422)
    outcome = plan_query(QueryIR.model_validate(parent.ir), ctx)
    if isinstance(outcome, PlanFailed) and any(
        e.code.startswith("UNKNOWN_")
        or e.code in {"OBJECT_STALE", "OBJECT_DEPRECATED", "NO_JOIN_PATH"}
        for e in outcome.errors
    ):
        raise AppError("METADATA_UPDATED", "元数据已更新，上一轮的口径不再适用，请重新提问", 422)


def continue_query(
    parent_query_id: str,
    request: ContinueRequest,
    principal: Principal,
    *,
    as_of: date | None = None,
    release_id: int | None = None,
    evaluation_fingerprint: str | None = None,
    allow_distractor_release: bool = False,
) -> QueryResponse:
    """Use the current actor and active release. Only isolated evaluation pins a version."""
    if release_id is not None and evaluation_fingerprint is None:
        raise AppError("FORBIDDEN", "续问必须使用当前活跃版本", 403)
    question = request.message or ("调整统计口径" if request.edits else "回答澄清问题")
    return run_query(
        QueryRequest(
            datasource_id=get_settings().datasource_id, question=question, options=request.options
        ),
        principal,
        parent_query_id=parent_query_id,
        followup=request,
        as_of=as_of,
        release_id=release_id,
        evaluation_fingerprint=evaluation_fingerprint,
        allow_distractor_release=allow_distractor_release,
    )
