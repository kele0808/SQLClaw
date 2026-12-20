from pathlib import Path

import pytest
import yaml

from text2sql.evaluation.dataset import AcceptanceQuestion, load_dataset
from text2sql.evaluation.synthetic.generator import TABLES

ROOT = Path(__file__).resolve().parents[3] / "benchmarks/acceptance"
BASE = {
    "id": "acc_001",
    "category": "single_table",
    "difficulty": "simple",
    "question": "工单数",
    "gold_sql": "SELECT COUNT(*) FROM t_work_order",
    "required_tables": ["t_work_order"],
    "expected_behavior": "ANSWER",
    "author": "fixture",
    "ir_expressibility": "EXPRESSIBLE",
}


def test_all_questions() -> None:
    dataset = load_dataset(ROOT, tables=TABLES)
    assert len(dataset.questions) == 50
    assert len(dataset.digest) == 64
    assert sum("semantic_trap" in q.tags for q in dataset.questions) >= 6
    assert sum(q.expected_behavior == "ABSTAIN" for q in dataset.questions) == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"gold_sql": None},
        {"gold_sql": "DELETE FROM t_work_order"},
        {"gold_sql": "SELECT 1; SELECT 2"},
        {"gold_sql": "SELECT * FROM t2s_business.t_work_order"},
        {"gold_sql": "SELECT 1 FOR UPDATE"},
        {"gold_sql": "SELECT SLEEP(1)"},
        {"status": "REVIEWED", "reviewed_by": "fixture"},
        {"expected_behavior": "REJECT"},
        {"category": "out_of_coverage", "expected_behavior": "ABSTAIN", "notes": "无数据"},
        {"gold_sql": "SELECT ROW_NUMBER() OVER() FROM t_work_order"},
    ],
)
def test_malformed_question(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        AcceptanceQuestion.model_validate(BASE | changes)


def test_filename_table_and_quota(tmp_path: Path) -> None:
    folder = tmp_path / "questions"
    folder.mkdir()
    path = folder / "acc_002.yaml"
    path.write_text(yaml.safe_dump(BASE))
    with pytest.raises(ValueError, match="filename"):
        load_dataset(tmp_path, tables=TABLES, allow_partial=True)
    path.rename(folder / "acc_001.yaml")
    with pytest.raises(ValueError, match="unknown"):
        load_dataset(tmp_path, tables=[], allow_partial=True)
    for i in range(2, 9):
        key = f"acc_{i:03}"
        (folder / f"{key}.yaml").write_text(yaml.safe_dump(BASE | {"id": key}))
    with pytest.raises(ValueError, match="quota"):
        load_dataset(tmp_path, tables=TABLES, allow_partial=True)
