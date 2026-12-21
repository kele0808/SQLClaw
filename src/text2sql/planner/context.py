"""Typed inputs and outcomes for deterministic query compilation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING, Literal

from text2sql.metadata.stale import StaleSet
from text2sql.planner.query_ir import Assumption, QueryIR
from text2sql.release.bundle import ReleaseBundle

if TYPE_CHECKING:
    from text2sql.planner.logical_plan import LogicalPlan


@dataclass(frozen=True)
class CompileContext:
    bundle: ReleaseBundle
    stale: StaleSet
    as_of: date
    max_limit: int


PlanErrorCode = Literal[
    "CLARIFICATION_PENDING",
    "UNKNOWN_METRIC",
    "UNKNOWN_DIMENSION",
    "UNKNOWN_REFERENCE",
    "OBJECT_DEPRECATED",
    "OBJECT_STALE",
    "AMBIGUOUS_JOIN_ROLE",
    "UNKNOWN_JOIN_ROLE",
    "NO_JOIN_PATH",
    "FANOUT_UNSAFE",
    "UNKNOWN_ENUM_VALUE",
    "INVALID_FILTER",
    "TENANT_KEY_FORBIDDEN",
    "SENSITIVE_COLUMN_FORBIDDEN",
    "INVALID_TIME_RANGE",
    "INVALID_TIME_FIELD",
    "INVALID_DERIVED_EXPR",
    "INVALID_WINDOW",
    "INVALID_TOP_N",
    "INVALID_RATIO_REF",
    "INVALID_NESTED_SOURCE",
    "UNSUPPORTED_ON_VERSION",
]


@dataclass(frozen=True)
class PlanOption:
    value: str
    label: str


@dataclass(frozen=True)
class PlanError:
    code: PlanErrorCode
    message: str
    path: str
    options: tuple[PlanOption, ...] = ()
    repairable: bool = True


@dataclass(frozen=True)
class Planned:
    ir: QueryIR
    plan: LogicalPlan


@dataclass(frozen=True)
class Unsupported:
    reason: Literal[
        "UNSUPPORTED_OPERATOR",
        "METRIC_NOT_DEFINED",
        "NESTING_TOO_DEEP",
        "OFFSET_WITH_TIME_DIMENSION",
    ]
    detail: str


@dataclass(frozen=True)
class PlanFailed:
    errors: tuple[PlanError, ...]


PlanOutcome = Planned | Unsupported | PlanFailed


@dataclass(frozen=True)
class OutputColumn:
    name: str
    kind: Literal[
        "DIMENSION_KEY", "DIMENSION_LABEL", "METRIC", "OFFSET_METRIC", "DERIVED", "WINDOW"
    ]
    ref: str


@dataclass(frozen=True)
class MetricLineage:
    metric: str
    source_tables: tuple[str, ...]
    source_columns: tuple[str, ...]
    aggregation: str
    filters: tuple[str, ...]
    time_field: str | None
    time_window: tuple[datetime, datetime] | None
    metadata_release_id: int


@dataclass(frozen=True)
class CompiledQuery:
    sql: str
    dialect: Literal["mysql"]
    target_version: tuple[int, int, int]
    tables: frozenset[str]
    edges_used: tuple[str, ...]
    output_columns: tuple[OutputColumn, ...]
    lineage: tuple[MetricLineage, ...]
    assumptions: tuple[Assumption, ...]


@dataclass(frozen=True)
class Compiled:
    ir: QueryIR
    query: CompiledQuery


CompileOutcome = Compiled | Unsupported | PlanFailed
