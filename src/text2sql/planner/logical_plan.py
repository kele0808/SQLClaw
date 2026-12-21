"""Resolved blocks use typed schema references and no raw SQL."""

from dataclasses import dataclass
from datetime import datetime

from text2sql.graph.models import JoinStep
from text2sql.planner.context import OutputColumn
from text2sql.planner.query_ir import (
    Assumption,
    Derived,
    Having,
    OrderItem,
    Scalar,
    TimeUnit,
    TopN,
    WindowSpec,
)


@dataclass(frozen=True)
class ResolvedFilter:
    column: str
    operator: str
    values: tuple[Scalar, ...]
    steps: tuple[JoinStep, ...] = ()


@dataclass(frozen=True)
class PreAggregate:
    step: JoinStep
    column: str
    aggregation: str
    filters: tuple[ResolvedFilter, ...]


@dataclass(frozen=True)
class DimensionBinding:
    dimension: str
    role: str | None
    steps: tuple[JoinStep, ...]
    key_column: str | None
    label_column: str
    grain: TimeUnit | None


@dataclass(frozen=True)
class Measure:
    output_name: str
    aggregation: str
    column: str
    conditions: tuple[ResolvedFilter, ...]
    is_preaggregated: bool = False


@dataclass(frozen=True)
class MetricBlock:
    block_id: str
    anchor: str
    pre_aggregate: PreAggregate | None
    inner_joins: tuple[JoinStep, ...]
    left_joins: tuple[JoinStep, ...]
    dimensions: tuple[DimensionBinding, ...]
    measures: tuple[Measure, ...]
    time_column: str | None
    window: tuple[datetime, datetime] | None
    offset_name: str | None
    filters: tuple[ResolvedFilter, ...]


@dataclass(frozen=True)
class LogicalPlan:
    blocks: tuple[MetricBlock, ...]
    ratios: tuple[tuple[str, str, str], ...]
    derived: tuple[Derived, ...]
    windows: tuple[WindowSpec, ...]
    top_n: TopN | None
    having: tuple[Having, ...]
    sort: tuple[OrderItem, ...]
    limit: int
    nested: "LogicalPlan | None"
    link_dimension: str | None
    output_columns: tuple[OutputColumn, ...]
    assumptions: tuple[Assumption, ...]
