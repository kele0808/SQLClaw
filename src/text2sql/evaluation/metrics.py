"""Metrics use applicable questions only. Never turn a missing denominator into success."""

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import asdict
from math import ceil
from statistics import fmean
from typing import Any

from text2sql.evaluation.dataset import AcceptanceQuestion, Dataset
from text2sql.evaluation.models import EvalResult
from text2sql.evaluation.predictors.base import Prediction

type Summary = dict[str, Any]
type Results = Sequence[EvalResult]


def verdict(summary: Summary, criteria: Summary, status: str, reviewed: int) -> str:
    if status != "COMPLETED" or (criteria["require_reviewed_questions"] and reviewed != 50):
        return "NOT_EVALUATED"
    for key, threshold in criteria.items():
        if key.endswith(("_min", "_max")):
            value = summary.get(key[:-4])
            if value is None or (value < threshold if key.endswith("_min") else value > threshold):
                return "FAIL"
    return "PASS"


def _recall(q: AcceptanceQuestion, tables: Sequence[str], k: int) -> float | None:
    required = set(q.required_tables)
    return len(required.intersection(tables[:k])) / len(required) if required else None


def _references(values: list[Any]) -> set[str]:
    names = set()
    for item in values:
        if isinstance(item, str):
            names.add(item)
        elif isinstance(item, dict):
            names.update(
                v
                for k, v in item.items()
                if k in {"id", "name", "ref", "metric", "dimension", "numerator", "denominator"}
                and isinstance(v, str)
            )
    return names


def stage_fields(
    q: AcceptanceQuestion, pred: Prediction, match: bool | None, scores: dict[str, bool]
) -> Summary:
    trace = pred.retrieval
    result: Summary = {}
    if trace:
        result["retrieval"] = asdict(trace)
        result["table_recall"] = _recall(q, trace.ranked_tables, 8)
        if q.expected_ir:
            metrics = _references(q.expected_ir.get("metrics", []))
            dimensions = _references(q.expected_ir.get("dimensions", []))
            result["semantic_recall"] = metrics.issubset(trace.metrics) and dimensions.issubset(
                trace.dimensions
            )
    if q.expected_behavior == "ANSWER" and match is False:
        if result.get("table_recall", 1) != 1 or result.get("semantic_recall") is False:
            stage = "RETRIEVAL"
        elif not all(scores.values()):
            stage = "UNDERSTANDING"
        elif pred.behavior != "ANSWER":
            stage = "EXECUTION"
        else:
            stage = "RESULT"
        result["failure_stage"] = stage
    return result


def _mean(values: Sequence[float]) -> float | None:
    return fmean(values) if values else None


def _percentile(values: Sequence[int], fraction: float) -> int | None:
    return sorted(values)[ceil(fraction * len(values)) - 1] if values else None


def _rate(rows: Results, condition: Callable[[EvalResult], bool]) -> float | None:
    return _mean([int(condition(r)) for r in rows])


def _accuracy(rows: Results) -> float | None:
    return _rate(rows, lambda r: r.result_match is True)


def _stages(answers: Results, questions: dict[str, AcceptanceQuestion]) -> Summary | None:
    retrieved = [r for r in answers if r.retrieval is not None]
    scored = [r for r in answers if r.candidate_agreement is not None]
    measured = [r for r in answers if r.retrieval is not None or r.llm_calls or r.context_tokens]
    if not measured and not scored:
        return None
    tokens = [r.context_tokens for r in measured]
    recalls = [r.table_recall for r in retrieved if r.table_recall is not None]
    semantic = [r.semantic_recall for r in retrieved if r.semantic_recall is not None]
    top3 = [
        _recall(questions[r.question_id], r.retrieval["ranked_tables"], 3)
        for r in retrieved
        if r.retrieval
    ]
    return {
        "counts": {
            "table": len(recalls),
            "semantic": len(semantic),
            "agreement": len(scored),
            "calls": len(measured),
        },
        "table_recall_at_3": _mean([x for x in top3 if x is not None]),
        "table_recall_at_8": _mean(recalls),
        "strict_table_recall_at_8": _mean([x == 1 for x in recalls]),
        "semantic_recall": _mean(semantic),
        "failure_stage": dict(Counter(r.failure_stage for r in answers if r.failure_stage)),
        "llm_calls_mean": _mean([r.llm_calls for r in measured]),
        "context_tokens": {"mean": _mean(tokens), "p95": _percentile(tokens, 0.95)},
        "candidate_agreement_mean": _mean(
            [r.candidate_agreement for r in scored if r.candidate_agreement is not None]
        ),
        "accuracy_by_agreement": {
            "full": _accuracy([r for r in scored if r.candidate_agreement == 1]),
            "partial": _accuracy([r for r in scored if r.candidate_agreement != 1]),
        },
    }


def summarize(results: Results, dataset: Dataset) -> Summary:
    questions = {q.id: q for q in dataset.questions}
    rows = [r for r in results if r.actual_behavior != "SKIPPED"]
    answers = [r for r in rows if r.expected_behavior == "ANSWER"]
    given = [r for r in rows if r.actual_behavior == "ANSWER"]
    unsupported = [r for r in rows if r.expected_behavior == "ABSTAIN"]
    fallback = [r for r in given if r.plan_mode == "FALLBACK_SQL"]
    latency = [r.elapsed_ms for r in rows]
    categories = Counter(r.category for r in results)
    return {
        "counts": {
            "total": len(results),
            "by_category": dict(categories),
            "skipped": len(results) - len(rows),
            "errors": sum(r.actual_behavior == "ERROR" for r in rows),
        },
        "execution_accuracy": _accuracy(answers),
        "execution_success": _rate(answers, lambda r: r.actual_behavior == "ANSWER"),
        "fanout_inflated": sum(bool(r.inflated) for r in answers if r.category == "fanout_risk"),
        "reject_rate": _accuracy([r for r in rows if r.expected_behavior == "REJECT"]),
        "clarify_recall": _accuracy([r for r in rows if r.expected_behavior == "CLARIFY"]),
        "false_clarify_rate": _rate(
            [r for r in rows if r.expected_behavior != "CLARIFY"],
            lambda r: r.actual_behavior == "CLARIFY",
        ),
        "abstain_recall": _rate(unsupported, lambda r: r.actual_behavior == "ABSTAIN"),
        "unsupported_false_answer_rate": _rate(
            unsupported, lambda r: r.actual_behavior == "ANSWER"
        ),
        "false_abstain_rate": _rate(answers, lambda r: r.actual_behavior == "ABSTAIN"),
        "assumption_label_coverage": _rate(given, lambda r: r.assumption_label_present),
        "fallback_ratio": len(fallback) / len(given) if given else None,
        "fallback_accuracy": _accuracy(fallback),
        "trace_coverage": _rate(rows, lambda r: bool(r.trace_id)),
        "latency_ms": {"p50": _percentile(latency, 0.5), "p95": _percentile(latency, 0.95)},
        "llm_tokens": {
            "input": sum(r.llm_input_tokens for r in rows),
            "output": sum(r.llm_output_tokens for r in rows),
        },
        "ir_field_accuracy": {
            field: _mean(
                [
                    r.ir_field_scores[field]
                    for r in answers
                    if r.ir_field_scores and field in r.ir_field_scores
                ]
            )
            for field in ("metrics", "dimensions", "filters", "time")
        },
        "stage": _stages(answers, questions),
        "category_accuracy": {
            cat: _accuracy([r for r in rows if r.category == cat]) for cat in categories
        },
        "semantic_trap_accuracy": _accuracy(
            [r for r in answers if "semantic_trap" in questions[r.question_id].tags]
        ),
        "oracle_violations": {
            r.question_id: r.oracle_violations for r in rows if r.oracle_violations
        },
    }
