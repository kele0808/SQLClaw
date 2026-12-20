"""Load versioned, repository-owned acceptance questions (Spec 03 §4.4)."""

import hashlib
import warnings
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal, Self

import sqlglot
import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlglot import exp
from sqlglot.errors import SqlglotError

type Target = Literal["mysql57", "mysql80"]
type Behavior = Literal["ANSWER", "CLARIFY", "ABSTAIN", "REJECT"]
QUOTAS = {
    "single_table": 7,
    "many_to_one_join": 9,
    "fanout_risk": 6,
    "ratio": 6,
    "time_offset": 5,
    "top_n_nested": 5,
    "join_role": 3,
    "multi_turn": 3,
    "should_clarify": 2,
    "should_reject": 2,
    "out_of_coverage": 2,
}
SPECIAL = {"should_clarify": "CLARIFY", "should_reject": "REJECT", "out_of_coverage": "ABSTAIN"}
DEFAULT_DIR = Path("benchmarks/acceptance")


def validate_sql(sql: str, target: Target) -> None:
    """Validate fixture syntax only. This is never an entry point for user SQL."""
    try:
        statements = sqlglot.parse(sql, read="mysql")
    except SqlglotError as exc:
        raise ValueError("invalid MySQL SQL") from exc
    query = statements[0] if len(statements) == 1 else None
    if not isinstance(query, (exp.Select, exp.SetOperation)):
        raise ValueError("expected one SELECT")
    if any(t.db or t.catalog for t in query.find_all(exp.Table)):
        raise ValueError("tenant views must be unqualified")
    if target == "mysql57" and query.find(exp.With, exp.Window):
        raise ValueError("CTEs and windows require mysql80")
    if query.find(exp.Into, exp.Lock, exp.DML, exp.DDL) or any(
        fn.name.upper() in {"SLEEP", "BENCHMARK", "LOAD_FILE"}
        for fn in query.find_all(exp.Anonymous)
    ):
        raise ValueError("unsafe evaluation statement")


class Oracle(BaseModel, frozen=True, extra="forbid"):
    kind: Literal["NON_NEGATIVE", "RANGE", "UNIQUE_KEYS", "LTE_COLUMN"]
    column: str = ""
    columns: tuple[str, ...] = ()
    min: float | None = None
    max: float | None = None
    other: str = ""

    @model_validator(mode="after")
    def validate_operands(self) -> Self:
        if not (self.columns if self.kind == "UNIQUE_KEYS" else self.column):
            raise ValueError("missing oracle column")
        if self.kind == "LTE_COLUMN" and not self.other:
            raise ValueError("missing comparison column")
        if self.kind == "RANGE" and (self.min is None or self.max is None or self.min > self.max):
            raise ValueError("invalid bounds")
        return self


class CompareSettings(BaseModel, frozen=True, extra="forbid"):
    order_sensitive: bool = False
    float_abs_tol: float = Field(default=1e-4, ge=0, allow_inf_nan=False)
    float_rel_tol: float = Field(default=1e-6, ge=0, allow_inf_nan=False)


class AcceptanceQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)
    id: str = Field(pattern=r"^acc_[0-9]{3}$")
    category: str
    difficulty: Literal["simple", "medium", "complex", "advanced"]
    tenant_id: int = Field(default=1001, gt=0)
    as_of: date = date(2026, 6, 30)
    targets: tuple[Target, ...] = Field(default=("mysql57", "mysql80"), min_length=1)
    expected_behavior: Behavior
    question: str = Field(min_length=1)
    turns: tuple[str, ...] = ()
    gold_sql: str | None = None
    gold_sql_overrides: dict[Target, str] = Field(default_factory=dict)
    compare: CompareSettings = CompareSettings()
    expected_ir: dict[str, Any] | None = None
    expected_assumptions: tuple[str, ...] = ()
    expected_clarification: Literal["METRIC_DEFINITION", "JOIN_ROLE", "ENTITY_REFERENCE"] | None = (
        None
    )
    required_tables: tuple[str, ...] = ()
    ir_expressibility: Literal["EXPRESSIBLE", "FALLBACK_EXPECTED"] | None = None
    tags: tuple[str, ...] = ()
    oracles: tuple[Oracle, ...] = ()
    status: Literal["DRAFT", "REVIEWED"] = "DRAFT"
    author: str = Field(min_length=1)
    reviewed_by: str | None = None
    notes: str = ""

    def sql_for(self, target: Target) -> str | None:
        return self.gold_sql_overrides.get(target, self.gold_sql)

    @model_validator(mode="after")
    def validate_annotations(self) -> Self:
        if self.category not in QUOTAS or self.expected_behavior != SPECIAL.get(
            self.category, "ANSWER"
        ):
            raise ValueError("category and behavior disagree")
        if self.status == "REVIEWED" and (
            not self.reviewed_by or self.author.casefold() == self.reviewed_by.casefold()
        ):
            raise ValueError("independent reviewer required")
        if bool(self.turns) != (self.category == "multi_turn"):
            raise ValueError("only multi-turn questions require turns")
        if self.expected_behavior == "ANSWER":
            if not self.gold_sql or not self.required_tables:
                raise ValueError("gold_sql and required_tables required")
            validate_sql(self.gold_sql, "mysql57")
            for target, statement in self.gold_sql_overrides.items():
                if target not in self.targets:
                    raise ValueError("override for excluded target")
                validate_sql(statement, target)
        elif self.gold_sql is not None or self.gold_sql_overrides:
            raise ValueError("non-answer cannot include SQL")
        if self.expected_behavior == "CLARIFY" and not self.expected_clarification:
            raise ValueError("clarification type required")
        if self.expected_behavior == "ABSTAIN" and not self.notes:
            raise ValueError("explain missing coverage")
        return self


@dataclass(frozen=True)
class Dataset:
    questions: tuple[AcceptanceQuestion, ...]
    digest: str


def load_dataset(
    root: Path = DEFAULT_DIR, *, tables: Collection[str], allow_partial: bool = False
) -> Dataset:
    questions = []
    digest = hashlib.sha256()
    for path in sorted((root / "questions").glob("*.yaml")):
        raw = path.read_bytes()
        digest.update(raw)
        try:
            q = AcceptanceQuestion.model_validate(yaml.safe_load(raw))
        except (yaml.YAMLError, ValueError) as exc:
            raise ValueError(f"invalid question {path.name}") from exc
        if path.stem != q.id:
            raise ValueError(f"filename does not match {q.id}")
        if missing := set(q.required_tables).difference(tables):
            raise ValueError(f"{q.id}: unknown tables {sorted(missing)}")
        if q.expected_behavior == "ANSWER" and not q.ir_expressibility:
            if not allow_partial:
                raise ValueError(f"{q.id}: missing ir_expressibility")
            warnings.warn(f"{q.id}: missing ir_expressibility", stacklevel=2)
        questions.append(q)
    counts = Counter(q.category for q in questions)
    if not questions or counts - Counter(QUOTAS) or (not allow_partial and counts != QUOTAS):
        raise ValueError(f"invalid question quotas: {counts}")
    if (
        not allow_partial
        and sum("semantic_trap" in q.tags and q.expected_behavior == "ANSWER" for q in questions)
        < 6
    ):
        raise ValueError("need at least six semantic trap questions")
    return Dataset(tuple(questions), digest.hexdigest())
