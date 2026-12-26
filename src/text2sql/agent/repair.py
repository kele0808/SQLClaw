"""One semantic repair allowance per question, shared by both plan modes."""

import json
from dataclasses import dataclass, field

from text2sql.core.config import get_settings
from text2sql.llm.base import LLMProvider
from text2sql.llm.context_builder import build_messages
from text2sql.llm.prompts import load_prompt
from text2sql.llm.structured import call_structured
from text2sql.planner.context import PlanFailed
from text2sql.planner.query_ir import QueryIR


@dataclass
class RepairBudget:
    limit: int = field(default_factory=lambda: get_settings().max_repair_attempts)
    categories: list[str] = field(default_factory=list, init=False)

    def claim(self, category: str) -> bool:
        if len(self.categories) >= self.limit:
            return False
        self.categories.append(category)
        return True


_BLOCKED = frozenset(
    {
        "TENANT_KEY_FORBIDDEN",
        "SENSITIVE_COLUMN_FORBIDDEN",
        "OBJECT_STALE",
        "AMBIGUOUS_JOIN_ROLE",
        "CLARIFICATION_PENDING",
        "UNSUPPORTED_ON_VERSION",
    }
)


def _repair_input(ir: QueryIR, errors: str) -> dict[str, str]:
    """Resolved entity names are for display, including in nested queries."""
    safe = ir.model_copy(deep=True)
    labels: set[str] = set()
    current = safe
    while True:
        current.fallback = None
        current.assumptions = []
        current.clarification = None
        for condition in current.filters:
            labels.update(label for label in condition.labels if label)
            condition.labels = []
        if current.source is None:
            break
        current = current.source.ir
    # A proposal can repeat a resolved label in an expression or a planner
    # diagnostic. Redact values before JSON encoding so quotes cannot hide it.
    ordered = sorted(labels, key=len, reverse=True)

    def redact(value: object) -> object:
        if isinstance(value, str):
            for label in ordered:
                value = value.replace(label, "[redacted]")
        elif isinstance(value, list):
            return [redact(item) for item in value]
        elif isinstance(value, dict):
            return {key: redact(item) for key, item in value.items()}
        return value

    return {
        "ir": json.dumps(redact(safe.model_dump(mode="json")), ensure_ascii=False),
        "planning_errors": str(redact(errors)),
    }


def repair_ir(
    provider: LLMProvider, budget: RepairBudget, question: str, ir: QueryIR, failed: PlanFailed
) -> QueryIR | None:
    """Keep policy errors and ambiguity out of the repair prompt."""
    if ir.plan_mode != "IR":
        return None
    if not failed.errors or any(not e.repairable or e.code in _BLOCKED for e in failed.errors):
        return None
    if not budget.claim(failed.errors[0].code):
        return None
    errors = "\n".join(
        f"{e.code} {e.message} " + ", ".join(o.value for o in e.options) for e in failed.errors
    )
    messages = build_messages(
        "repair_ir",
        instructions=load_prompt("repair_ir"),
        data_sections=_repair_input(ir, errors),
        question=question,
    )
    repaired, _ = call_structured(
        provider,
        "repair_ir",
        messages,
        QueryIR,
        max_output_tokens=get_settings().llm_max_output_tokens,
    )
    return repaired
