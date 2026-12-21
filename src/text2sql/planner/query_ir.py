"""Query IR v2. Only typed references enter the planner (Spec 06 §4.2)."""

import hashlib
from datetime import date
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from text2sql.metadata.snapshot import canonical_json


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


TimeUnit = Literal["DAY", "WEEK", "MONTH", "QUARTER", "YEAR"]
Order = Literal["ASC", "DESC"]
Scalar = str | int | float | bool | None


class TimeRange(_Model):
    type: Literal["RELATIVE", "CALENDAR_TO_DATE", "PREVIOUS_PERIOD", "ABSOLUTE", "ALL"]
    value: int | None = Field(default=None, ge=1)
    unit: TimeUnit | None = None
    start: date | None = None
    end: date | None = None
    time_field: str | None = None

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        if self.type in ("RELATIVE", "CALENDAR_TO_DATE", "PREVIOUS_PERIOD") and not self.unit:
            raise ValueError("calendar range requires unit")
        if self.type == "RELATIVE" and not self.value:
            raise ValueError("relative range requires value")
        if self.type == "ABSOLUTE" and not (self.start and self.end):
            raise ValueError("absolute range requires bounds")
        return self


class RatioMetricRef(_Model):
    id: str
    type: Literal["RATIO"]
    numerator: str
    denominator: str


MetricRef = str | RatioMetricRef


class DimensionRef(_Model):
    id: str
    join_role: str | None = None
    grain: TimeUnit | None = None

    @model_validator(mode="after")
    def check_grain(self) -> Self:
        if (self.id == "time") != (self.grain is not None):
            raise ValueError("only the time dimension requires grain")
        return self


class Filter(_Model):
    dimension: str | None = None
    column: str | None = None
    join_role: str | None = None
    op: Literal[
        "=",
        "!=",
        ">",
        ">=",
        "<",
        "<=",
        "IN",
        "NOT_IN",
        "BETWEEN",
        "IS_NULL",
        "IS_NOT_NULL",
        "CONTAINS",
    ]
    values: list[Scalar] = []
    match_on: Literal["key", "label"] = "key"
    labels: list[str] = []

    @model_validator(mode="after")
    def check_target(self) -> Self:
        if bool(self.dimension) == bool(self.column):
            raise ValueError("exactly one filter target required")
        return self


class TimeOffset(_Model):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,15}$")
    unit: TimeUnit
    value: int
    align: Literal["SAME_PERIOD"] = "SAME_PERIOD"


class Derived(_Model):
    name: str
    expr: str


class OrderItem(_Model):
    by: str
    order: Order = "DESC"


class WindowSpec(_Model):
    name: str
    func: Literal["RANK", "DENSE_RANK", "ROW_NUMBER", "CUMULATIVE_SUM"]
    by: str | None = None
    partition_by: list[str] = []
    order_by: list[OrderItem]


class TopN(_Model):
    n: int = Field(ge=1, le=100)
    by: str
    order: Order = "DESC"
    scope: Literal["GLOBAL", "PER_GROUP"] = "GLOBAL"
    partition_by: list[str] = []


class Having(_Model):
    by: str
    op: Literal["=", "!=", ">", ">=", "<", "<="]
    value: float


class NestedSource(_Model):
    ir: "QueryIR"
    link_dimension: str


class Assumption(_Model):
    type: Literal[
        "DEFAULT_TIME_FIELD",
        "DEFAULT_TIME_RANGE",
        "DEFAULT_JOIN_ROLE",
        "METRIC_STATUS",
        "DEFINITION_STATUS",
        "DEFAULT_FILTER",
        "FANOUT_DISTINCT",
        "TOP_N_TIES",
        "LIMIT_CLAMPED",
        "FALLBACK_SQL",
    ]
    value: str
    source: str


class FallbackInfo(_Model):
    reason: Literal[
        "UNSUPPORTED_OPERATOR",
        "METRIC_NOT_DEFINED",
        "NESTING_TOO_DEEP",
        "OFFSET_WITH_TIME_DIMENSION",
    ]
    detail: str
    allowed_tables: list[str] = []
    allowed_join_edges: list[str] = []


class QueryIR(_Model):
    ir_version: Literal[2] = 2
    plan_mode: Literal["IR", "FALLBACK_SQL"] = "IR"
    intent: Literal["ANALYTICAL_QUERY"] = "ANALYTICAL_QUERY"
    metrics: list[MetricRef]
    dimensions: list[DimensionRef] = []
    time_range: TimeRange | None = None
    time_offsets: list[TimeOffset] = []
    derived: list[Derived] = []
    window: list[WindowSpec] = []
    top_n: TopN | None = None
    filters: list[Filter] = []
    having: list[Having] = []
    sort: list[OrderItem] = []
    limit: int | None = Field(default=None, ge=1)
    source: NestedSource | None = None
    assumptions: list[Assumption] = []
    clarification: dict[str, Any] | None = None
    fallback: FallbackInfo | None = None

    @field_validator("dimensions", mode="before", json_schema_input_type=list[str | DimensionRef])
    @classmethod
    def normalize_dimensions(cls, values: Any) -> Any:
        if not isinstance(values, (list, tuple)):
            return values
        return [{"id": v} if isinstance(v, str) else v for v in values]


def _canonicalize(data: dict[str, Any]) -> None:
    # Display labels change with the user, but the planned query stays the same.
    data.pop("assumptions", None)
    data.pop("clarification", None)
    if data["fallback"]:
        data["fallback"].pop("detail", None)
    for item in data["filters"]:
        item.pop("labels", None)
    for key in ("metrics", "dimensions", "filters", "having"):
        data[key].sort(key=canonical_json)
    if data["source"]:
        _canonicalize(data["source"]["ir"])


def canonical_ir_hash(ir: QueryIR) -> str:
    """Vote on planned structure. Compilation caching must retain display fields."""
    data = ir.model_dump(mode="json")
    _canonicalize(data)
    return hashlib.sha256(canonical_json(data).encode()).hexdigest()
