"""Shared offline predictor contract (Spec 03 §4.7)."""

from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, Protocol

from text2sql.evaluation.comparison import ResultSet
from text2sql.evaluation.dataset import AcceptanceQuestion, Target


@dataclass(frozen=True)
class EvalItem:
    question: AcceptanceQuestion
    target: Target


@dataclass(frozen=True)
class RunContext:
    datasource_id: str
    release_id: int
    as_of: date
    tenant_id: int
    distractors: int = 0
    data_fingerprint: str | None = None


@dataclass(frozen=True)
class RetrievalTrace:
    ranked_tables: tuple[str, ...]
    metrics: tuple[str, ...]
    dimensions: tuple[str, ...]


@dataclass(frozen=True)
class Prediction:
    behavior: Literal["ANSWER", "CLARIFY", "REJECT", "ABSTAIN", "ERROR", "SKIPPED"]
    sql: str | None = None
    result: ResultSet | None = None
    ir: dict[str, Any] | None = None
    plan_mode: Literal["IR", "FALLBACK_SQL"] | None = None
    assumptions: tuple[str, ...] = ()
    assumption_label: str | None = None
    clarification_type: str | None = None
    error_category: str | None = None
    query_id: str | None = None
    trace_id: str | None = None
    llm_input_tokens: int = 0
    llm_output_tokens: int = 0
    elapsed_ms: int = 0
    retrieval: RetrievalTrace | None = None
    candidate_agreement: float | None = None
    llm_calls: int = 0
    context_tokens: int = 0


class Predictor(Protocol):
    name: str

    def predict(self, item: EvalItem, ctx: RunContext) -> Prediction: ...
