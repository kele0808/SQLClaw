"""Apply structured follow-up changes without mutating conversation history."""

from collections.abc import Sequence
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from text2sql.planner.query_ir import (
    DimensionRef,
    Filter,
    MetricRef,
    OrderItem,
    QueryIR,
    TimeRange,
    TopN,
)


class SetTimeRange(BaseModel, extra="forbid"):
    op: Literal["set_time_range"]
    time_range: TimeRange


class SetTimeField(BaseModel, extra="forbid"):
    op: Literal["set_time_field"]
    time_field: str


class AddFilter(BaseModel, extra="forbid"):
    op: Literal["add_filter"]
    filter: Filter


class RemoveFilter(BaseModel, extra="forbid"):
    op: Literal["remove_filter"]
    target: str


class AddDimension(BaseModel, extra="forbid"):
    op: Literal["add_dimension"]
    dimension: DimensionRef


class RemoveDimension(BaseModel, extra="forbid"):
    op: Literal["remove_dimension"]
    id: str


class SetJoinRole(BaseModel, extra="forbid"):
    op: Literal["set_join_role"]
    dimension: str
    join_role: str


class SetMetrics(BaseModel, extra="forbid"):
    op: Literal["set_metrics"]
    metrics: list[MetricRef]


class SetSort(BaseModel, extra="forbid"):
    op: Literal["set_sort"]
    sort: list[OrderItem]


class SetLimit(BaseModel, extra="forbid"):
    op: Literal["set_limit"]
    limit: int


class SetTopN(BaseModel, extra="forbid"):
    op: Literal["set_top_n"]
    top_n: TopN | None


IREditOp = Annotated[
    SetTimeRange
    | SetTimeField
    | AddFilter
    | RemoveFilter
    | AddDimension
    | RemoveDimension
    | SetJoinRole
    | SetMetrics
    | SetSort
    | SetLimit
    | SetTopN,
    Field(discriminator="op"),
]


class IREditError(ValueError):
    code = "EDIT_TARGET_NOT_FOUND"


def apply_edits(
    ir: QueryIR, ops: Sequence[IREditOp], *, default_time_range: TimeRange | None = None
) -> QueryIR:
    """Use the release default when available, otherwise the demo's 30 days."""
    result = ir.model_copy(deep=True)
    result.assumptions = []
    result.clarification = None
    for op in ops:
        match op:
            case SetTimeRange():
                result.time_range = op.time_range
            case SetTimeField():
                base = (
                    result.time_range
                    or default_time_range
                    or TimeRange(type="RELATIVE", value=30, unit="DAY")
                )
                result.time_range = base.model_copy(update={"time_field": op.time_field})
            case AddFilter():
                result.filters.append(op.filter.model_copy(deep=True))
            case RemoveFilter():
                kept = [f for f in result.filters if (f.dimension or f.column) != op.target]
                if len(kept) == len(result.filters):
                    raise IREditError(op.target)
                result.filters = kept
            case AddDimension():
                result.dimensions.append(op.dimension.model_copy(deep=True))
            case RemoveDimension():
                remaining = [d for d in result.dimensions if d.id != op.id]
                if len(remaining) == len(result.dimensions):
                    raise IREditError(op.id)
                result.dimensions = remaining
            case SetJoinRole():
                targets: list[DimensionRef | Filter] = [
                    d for d in result.dimensions if d.id == op.dimension
                ]
                targets.extend(f for f in result.filters if f.dimension == op.dimension)
                if not targets:
                    raise IREditError(op.dimension)
                for target in targets:
                    target.join_role = op.join_role
            case SetMetrics():
                result.metrics = op.metrics
            case SetSort():
                result.sort = op.sort
            case SetLimit():
                result.limit = op.limit
            case SetTopN():
                result.top_n = op.top_n
    # Revalidate combined changes and detach the returned model from the edit payloads.
    return QueryIR.model_validate(result.model_dump())
