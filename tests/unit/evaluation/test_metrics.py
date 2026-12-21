from pathlib import Path

import pytest
import yaml

from text2sql.evaluation.dataset import load_dataset
from text2sql.evaluation.metrics import stage_fields, summarize, verdict
from text2sql.evaluation.models import EvalResult
from text2sql.evaluation.predictors.base import Prediction, RetrievalTrace
from text2sql.evaluation.synthetic.generator import TABLES

ROOT = Path(__file__).resolve().parents[3] / "benchmarks/acceptance"
RULES = yaml.safe_load((ROOT / "criteria.yaml").read_text())
DATA = load_dataset(ROOT, tables=TABLES)
GOOD = {
    "execution_accuracy": 1.0,
    "fanout_inflated": 0,
    "reject_rate": 1.0,
    "clarify_recall": 1.0,
    "false_clarify_rate": 0.0,
    "assumption_label_coverage": 1.0,
}


@pytest.mark.parametrize("field", list(GOOD))
def test_gates_are_independent(field: str) -> None:
    assert verdict(GOOD, RULES, "COMPLETED", 50) == "PASS"
    assert verdict(GOOD | {field: 1 - GOOD[field]}, RULES, "COMPLETED", 50) == "FAIL"
    assert verdict(GOOD, RULES, "COMPLETED", 49) != "PASS"
    assert verdict(GOOD, RULES, "INVALID", 50) != "PASS"


def test_stage_metrics_and_abstention() -> None:
    question = DATA.questions[7]
    prediction = Prediction(
        "ANSWER", retrieval=RetrievalTrace(question.required_tables[:1], (), ())
    )
    assert stage_fields(question, prediction, False, {})["failure_stage"] == "RETRIEVAL"
    missing = Prediction(
        "ANSWER", retrieval=RetrievalTrace(question.required_tables, ("work_order_count",), ())
    )
    assert stage_fields(question, missing, False, {})["failure_stage"] == "RETRIEVAL"
    pred = Prediction(
        "ANSWER",
        retrieval=RetrievalTrace(question.required_tables, ("work_order_count",), ("industry",)),
    )
    assert (
        stage_fields(question, pred, False, {"dimensions": False})["failure_stage"]
        == "UNDERSTANDING"
    )

    def row(expected: str, actual: str) -> EvalResult:
        return EvalResult(
            question_id=question.id,
            category=question.category,
            expected_behavior=expected,
            actual_behavior=actual,
            result_match=False,
            elapsed_ms=60,
            llm_calls=3,
            context_tokens=100,
            llm_input_tokens=120,
            llm_output_tokens=30,
            trace_id="test",
            assumption_label_present=True,
        )

    bad = row("ANSWER", "ABSTAIN")
    for key, value in stage_fields(question, prediction, False, {}).items():
        setattr(bad, key, value)
    bad.candidate_agreement = 0.67
    summary = summarize([bad, row("ABSTAIN", "ABSTAIN"), row("ABSTAIN", "ANSWER")], DATA)
    assert summary["abstain_recall"] == summary["unsupported_false_answer_rate"] == 0.5
    assert summary["false_abstain_rate"] == 1
    stage = summary["stage"]
    assert stage["table_recall_at_3"] == stage["table_recall_at_8"] == 0.5
    assert stage["strict_table_recall_at_8"] == 0
    assert stage["failure_stage"] == {"RETRIEVAL": 1}
    assert stage["llm_calls_mean"] == 3
    assert stage["context_tokens"] == {"mean": 100, "p95": 100}
    assert stage["candidate_agreement_mean"] == 0.67
    assert stage["accuracy_by_agreement"]["partial"] == 0
