"""YAML contracts for the semantic layer (Spec 05 §4.1)."""

from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from text2sql.core.errors import SEMANTIC_INVALID, AppError

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")]
type Kind = Literal["METRIC", "DIMENSION", "ENUM", "TERM", "COLUMN", "DEFAULTS", "EXAMPLE"]
type Aggregation = Literal["count", "count_distinct", "sum", "avg", "min", "max"]
type Scalar = str | int | float | bool


@dataclass(frozen=True)
class SemanticIssue:
    object_type: Kind
    name: str
    code: str
    message: str
    severity: Literal["ERROR", "WARNING"] = "ERROR"


class SemanticLoadError(AppError):
    def __init__(self, issues: tuple[SemanticIssue, ...]):
        self.issues = issues
        super().__init__(SEMANTIC_INVALID, f"{len(issues)} semantic issues", 422)


class Definition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class DomainDef(Definition):
    name: Name
    display_name: str
    tables: tuple[str, ...]


class ModelDef(Definition):
    name: Name
    database: str
    description: str = ""
    domains: tuple[DomainDef, ...] = ()


class Reviewed(Definition):
    owner: str | None = None
    reviewer: str | None = None
    reviewed_at: date | None = None
    status: Literal["VERIFIED", "DRAFT", "REVIEWING", "DEPRECATED"] = "DRAFT"
    domain: str | None = None


class Named(Reviewed):
    name: Name
    display_name: str = Field(min_length=1)
    description: str = ""
    synonyms: tuple[str, ...] = ()


class FilterDef(Definition):
    table: str | None = None
    column: str
    operator: Literal["=", "!=", ">", ">=", "<", "<=", "in", "not_in", "is_null", "is_not_null"]
    value: Scalar | tuple[Scalar, ...] | None = None

    @model_validator(mode="after")
    def validate_operand(self) -> Self:
        if self.operator in ("in", "not_in"):
            if not isinstance(self.value, tuple) or not self.value:
                raise ValueError("membership requires a nonempty list")
        elif self.operator in ("is_null", "is_not_null"):
            if self.value is not None:
                raise ValueError("null checks have no operand")
        elif self.value is None or isinstance(self.value, tuple):
            raise ValueError("comparison requires a scalar")
        return self


class PerDef(Definition):
    table: str
    via_edge: str
    aggregation: Aggregation


class Expression(Definition):
    aggregation: Aggregation
    table: str
    column: str
    per: PerDef | None = None


class TimeDimension(Definition):
    table: str | None = None
    column: str


class MetricDef(Named):
    type: Literal["simple", "ratio"]
    expression: Expression | None = None
    filters: tuple[FilterDef, ...] = ()
    numerator: str | None = None
    denominator: str | None = None
    time_dimension: TimeDimension
    value_range: tuple[float | None, float | None] | None = None
    unit: str = ""

    @model_validator(mode="after")
    def validate_shape(self) -> Self:
        if self.type == "simple":
            if not self.expression or self.numerator or self.denominator:
                raise ValueError("simple metrics require one expression")
        elif not self.numerator or not self.denominator or self.expression or self.filters:
            raise ValueError("ratios require two component references")
        return self


class Source(Definition):
    table: str
    column: str
    key_column: str | None = None


class JoinPathDef(Definition):
    role: str
    from_table: str
    edges: tuple[str, ...]
    default: bool = False
    label: str


class EntityLookup(Definition):
    match: Literal["exact", "contains"]
    max_candidates: int = Field(default=10, gt=0)


class DimensionDef(Named):
    source: Source
    join_paths: tuple[JoinPathDef, ...] = ()
    allows_fanout: bool = False
    entity_lookup: EntityLookup | None = None


class EnumValue(Definition):
    code: int | str
    label: str
    synonyms: tuple[str, ...] = ()


class EnumDef(Reviewed):
    column: str
    values: tuple[EnumValue, ...] = Field(min_length=1)


class TermCandidate(Definition):
    kind: Literal["metric", "dimension", "enum_value", "table"]
    ref: str


class TermDef(Definition):
    term: str
    candidates: tuple[TermCandidate, ...] = Field(min_length=1)
    default: str | None = None


class ColumnAnnotation(Definition):
    description: str | None = None
    synonyms: tuple[str, ...] = ()
    deprecated: bool = False
    note: str = ""
    sensitivity: Literal["NONE", "PII", "SECRET"] = "NONE"
    masking: Literal["PHONE", "EMAIL", "FULL"] | None = None
    role: Literal["tenant_key"] | None = None
    value_index: bool | None = None
    values: tuple[str, ...] = ()

    @property
    def private(self) -> bool:
        return self.sensitivity != "NONE" or self.role == "tenant_key"


class DefaultTime(Definition):
    type: Literal["RELATIVE"]
    value: int = Field(gt=0)
    unit: Literal["DAY", "WEEK", "MONTH", "QUARTER", "YEAR"]


class Defaults(Definition):
    default_time_range: DefaultTime
    default_limit: int = Field(gt=0)
    default_filters: dict[str, tuple[FilterDef, ...]] = Field(default_factory=dict)


class ExampleDef(Reviewed):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")
    question: str = Field(min_length=1)
    paraphrases: tuple[str, ...] = ()
    ir: dict[str, Any]
    source_query_id: str | None = None


class SemanticDefinitions(Definition):
    model: ModelDef
    defaults: Defaults
    columns: dict[str, ColumnAnnotation]
    enums: tuple[EnumDef, ...]
    terms: tuple[TermDef, ...]
    metrics: tuple[MetricDef, ...]
    dimensions: tuple[DimensionDef, ...]
    examples: tuple[ExampleDef, ...] = ()
