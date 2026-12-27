"""Turn a single follow-up action into an untrusted IR for fresh planning."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Literal, Self

from pydantic import BaseModel, ValidationError, model_validator

from text2sql.agent.catalog import understanding_sections
from text2sql.clarify.ambiguity import Clarification
from text2sql.core.config import get_settings
from text2sql.core.errors import VALIDATION_ERROR, AppError
from text2sql.llm.base import LLMProvider
from text2sql.llm.context_builder import build_messages
from text2sql.llm.prompts import load_prompt
from text2sql.llm.structured import call_structured
from text2sql.planner.context import CompileContext
from text2sql.planner.ir_edit import IREditError, IREditOp, SetTimeField, SetTimeRange, apply_edits
from text2sql.planner.query_ir import QueryIR, TimeRange
from text2sql.retrieval.keyword import RetrievalResult

if TYPE_CHECKING:
    from text2sql.agent.records import QueryExecution
    from text2sql.conversation.service import ContinueRequest


class EditDecision(BaseModel, extra="forbid"):
    kind: Literal["EDIT", "NEW_QUESTION", "UNRESOLVABLE"]
    ops: list[IREditOp] = []
    option_id: str | None = None
    reason: str = ""

    @model_validator(mode="after")
    def check_payload(self) -> Self:
        if int(bool(self.ops)) + int(self.option_id is not None) != int(self.kind == "EDIT"):
            raise ValueError("EDIT requires either operations or a clarification option")
        return self


def _decide(
    message: str,
    ir: QueryIR,
    pending: Clarification | None,
    ctx: CompileContext,
    provider: LLMProvider,
) -> EditDecision:
    sections = understanding_sections(ctx, RetrievalResult((), (), (), (), (), {}), 0)
    safe = ir.model_copy(deep=True)
    current: QueryIR | None = safe
    while current:
        current.clarification = None
        current.fallback = None
        for condition in current.filters:
            condition.labels = []
        current = current.source.ir if current.source else None
    sections["parent_ir"] = safe.model_dump_json(exclude_none=True)
    if pending:
        # Entity labels originate from gateway rows. A positional answer can
        # still select a stored option without sending names to the model.
        options = [
            {
                "id": opt.id,
                "label": f"选项 {i}" if pending.type == "ENTITY_REFERENCE" else opt.label,
            }
            for i, opt in enumerate(pending.options, 1)
        ]
        sections["clarification"] = json.dumps(
            {
                "question": pending.question,
                "options": options,
                "default_option_id": pending.default_option_id,
            },
            ensure_ascii=False,
        )
    messages = build_messages(
        "edit_ir", instructions=load_prompt("edit_ir"), data_sections=sections, question=message
    )
    decision, _ = call_structured(
        provider,
        "edit_ir",
        messages,
        EditDecision,
        max_output_tokens=get_settings().llm_max_output_tokens,
    )
    return decision


def _apply(ir: QueryIR, ops: list[IREditOp], ctx: CompileContext) -> QueryIR:
    # A range edit that omits the field must preserve a previous explicit choice.
    field = ir.time_range.time_field if ir.time_range else None
    normalized: list[IREditOp] = []
    for op in ops:
        if isinstance(op, SetTimeField):
            field = op.time_field
        elif isinstance(op, SetTimeRange):
            field = op.time_range.time_field or field
            op = SetTimeRange(
                op="set_time_range",
                time_range=op.time_range.model_copy(update={"time_field": field}),
            )
        normalized.append(op)
    default = TimeRange.model_validate(ctx.bundle.semantic.defaults.default_time_range.model_dump())
    try:
        edited = apply_edits(ir, normalized, default_time_range=default)
    except IREditError as exc:
        raise AppError(exc.code, "未找到需要修改的查询条件", 422) from exc
    except ValidationError as exc:
        raise AppError(VALIDATION_ERROR, "查询修改无效", 422) from exc
    # Only the range is materialized by the planner. Implicit roles and
    # fields are already represented by their absence in the stored IR.
    if not any(isinstance(op, SetTimeRange) for op in ops):
        edited.assumptions = [a for a in ir.assumptions if a.type == "DEFAULT_TIME_RANGE"]
    return edited


def resolve_followup(
    request: ContinueRequest, parent: QueryExecution, ctx: CompileContext, provider: LLMProvider
) -> QueryIR | None:
    """Return None only for a new question. The caller owns authorization."""
    invalid = AppError(VALIDATION_ERROR, "当前查询不支持此操作", 422)
    choose = AppError(VALIDATION_ERROR, "请从候选中选择一个", 422)
    pending = None
    if parent.status in ("failed", "rejected") and request.message:
        return None
    try:
        if parent.status == "needs_clarification":
            pending = Clarification.model_validate(parent.clarification)
            ir = pending.pending_ir
        elif parent.status == "completed":
            ir = QueryIR.model_validate(parent.ir)
        else:
            raise invalid
    except ValidationError as exc:
        raise invalid from exc
    if request.edits:
        if pending:
            raise invalid
        return _apply(ir, request.edits, ctx)
    option_id = request.option_id
    if request.message:
        decision = _decide(request.message, ir, pending, ctx, provider)
        if decision.kind == "UNRESOLVABLE":
            raise AppError("UNRESOLVABLE", "请说明具体名称或条件", 422)
        if decision.kind == "NEW_QUESTION":
            if pending:
                raise choose
            return None
        if decision.ops:
            return _apply(ir, decision.ops, ctx)
        option_id = decision.option_id
    if not pending:
        raise invalid
    if request.accept_default:
        option_id = pending.default_option_id
    for option in pending.options:
        if option.id == option_id and option.edits:
            return _apply(ir, option.edits, ctx)
    raise choose
