"""Submit compiler output to the gateway without a model repair path."""

import logging

from text2sql.core.errors import INTERNAL_ERROR, AppError
from text2sql.execution.errors import GatewayError
from text2sql.execution.gateway import CheckResult, ExecutionResult, Gateway
from text2sql.planner.context import CompileContext, Compiled
from text2sql.security.principals import Principal
from text2sql.sql.validator.pipeline import ExecutionRequest

_logger = logging.getLogger(__name__)


def execute_compiled(
    compiled: Compiled,
    ctx: CompileContext,
    gateway: Gateway,
    principal: Principal,
    query_id: str,
    *,
    auto_execute: bool,
    deadline_monotonic: float | None = None,
) -> CheckResult | ExecutionResult:
    req = ExecutionRequest(
        compiled.query.sql,
        principal,
        ctx.bundle,
        ctx.stale,
        "IR",
        query_id,
        ctx.max_limit,
        deadline_monotonic=deadline_monotonic,
    )
    try:
        return gateway.execute(req) if auto_execute else gateway.check(req)
    except GatewayError as error:
        # Policy, live schema changes and capacity errors remain actionable.
        # Invalid compiler output is a defect. The gateway audit already has
        # the SQL, so correlate by query ID without copying literals to logs.
        if error.stage not in {"AST", "OBJECT", "SEMANTIC"} or error.category in {
            "STALE_OBJECT",
            "VERSION_UNSUPPORTED",
            "PERMISSION_DENIED",
        }:
            raise
        _logger.error(
            "Compiler validation failed query=%s release=%s stage=%s category=%s",
            query_id,
            ctx.bundle.release_id,
            error.stage,
            error.category,
        )
        raise AppError(INTERNAL_ERROR, "生成的查询未通过校验", 500) from error
