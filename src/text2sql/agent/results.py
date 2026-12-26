"""Describe an audited result without retaining its rows in the report."""

import json
from dataclasses import dataclass
from decimal import Decimal

from pydantic import BaseModel, Field

from text2sql.agent.lineage import fallback_lineage
from text2sql.clarify.assumptions import render_label
from text2sql.core.config import get_settings
from text2sql.execution.gateway import ExecutionResult
from text2sql.execution.result_validator import validate_result
from text2sql.llm.base import LLMProvider
from text2sql.llm.context_builder import build_messages
from text2sql.llm.prompts import load_prompt
from text2sql.llm.structured import call_structured
from text2sql.planner.context import CompiledQuery, MetricLineage
from text2sql.planner.query_ir import Assumption, QueryIR
from text2sql.release.bundle import ReleaseBundle


@dataclass(frozen=True)
class ResultReport:
    lineage: tuple[MetricLineage, ...]
    label: str
    explanation: str
    warnings: tuple[str, ...]


class _Explanation(BaseModel, extra="forbid"):
    explanation: str = Field(min_length=1)


def _summary(result: ExecutionResult, compiled: CompiledQuery) -> str:
    # Only compiler-bound metrics are eligible. Neither a model-authored
    # alias nor a numeric dimension (e.g. a customer ID) is a measure.
    stats: dict[str, object] = {}
    names = []
    for i, column in enumerate(compiled.output_columns):
        if result.columns[i].masked:
            continue
        names.append(column.name)
        if column.kind not in {"METRIC", "OFFSET_METRIC", "DERIVED", "WINDOW"}:
            continue
        values = [
            Decimal(str(row[i]))
            for row in result.rows
            if isinstance(row[i], (int, float, Decimal)) and not isinstance(row[i], bool)
        ]
        if values:
            stats[column.name] = {"min": min(values), "max": max(values), "sum": sum(values)}
    return json.dumps(
        {"columns": names, "row_count": result.row_count, "metrics": stats},
        default=str,
        ensure_ascii=False,
    )


def describe_result(
    result: ExecutionResult,
    compiled: CompiledQuery | None,
    ir: QueryIR | None,
    bundle: ReleaseBundle,
    *,
    assumptions: tuple[Assumption, ...] = (),
    provider: LLMProvider | None = None,
) -> ResultReport:
    warnings = result.warnings + validate_result(result, compiled, ir, bundle)
    sources = compiled.lineage if compiled else fallback_lineage(result.executed_sql, bundle)
    label = render_label(
        compiled.assumptions if compiled else assumptions, ir if compiled else None, sources
    )
    names = []
    if compiled:
        metrics = {m.name: m.display_name for m in bundle.semantic.metrics()}
        dimensions = {d.name: d.display_name for d in bundle.semantic.dimensions()}
        for column in compiled.output_columns:
            if column.kind == "DIMENSION_LABEL":
                names.append(dimensions.get(column.ref, column.name))
            elif column.kind in {"METRIC", "OFFSET_METRIC"}:
                names.append(metrics.get(column.ref.partition("@")[0], column.name))
    subject = "、".join(dict.fromkeys(names)) or "本次查询"
    if result.truncated:
        summary = f"结果已截断，只显示前 {result.row_count} 行"
    elif not result.row_count:
        summary = "没有符合条件的数据"
    else:
        summary = f"返回 {result.row_count} 行"
    explanation = f"{subject}{summary}。{label}"
    settings = get_settings()
    if settings.llm_explain_results and provider and compiled:
        messages = build_messages(
            "explain",
            instructions=load_prompt("explain"),
            data_sections={"summary": _summary(result, compiled)},
            question="",
        )
        extra, _ = call_structured(
            provider,
            "explain",
            messages,
            _Explanation,
            max_output_tokens=settings.llm_max_output_tokens,
        )
        explanation += extra.explanation
    return ResultReport(sources, label, explanation, warnings)
