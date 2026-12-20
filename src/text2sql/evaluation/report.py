"""Rebuild reports from evaluation history, without re-executing queries."""

import json
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from text2sql.db.system import session_scope
from text2sql.evaluation.models import EvalResult, EvalRun

REPORT_DIR = Path("reports/eval")


def _results(session: Session, run_id: int) -> dict[str, EvalResult]:
    rows = session.scalars(
        select(EvalResult).filter_by(run_id=run_id).order_by(EvalResult.question_id)
    )
    return {row.question_id: row for row in rows}


def _changes(
    current: dict[str, EvalResult], previous: dict[str, EvalResult]
) -> dict[str, list[str]]:
    def changed(to: bool) -> list[str]:
        return [
            key
            for key, item in current.items()
            if key in previous
            and item.result_match is to
            and previous[key].result_match is (not to)
        ]

    return {"new_failures": changed(False), "new_passes": changed(True)}


def _scale(session: Session, run: EvalRun, criteria: dict[str, Any]) -> list[dict[str, Any]]:
    base = (
        run.datasource_id.removesuffix(f"__d{run.distractors}")
        if run.distractors
        else run.datasource_id
    )
    rows = []
    baseline = None
    for n in sorted(set(criteria["distractor_levels"]) | {run.distractors}):
        source = f"{base}__d{n}" if n else base
        # Partial runs and different fixture contents must not distort the curve.
        query = (
            select(EvalRun)
            .filter_by(
                status="COMPLETED",
                target=run.target,
                predictor=run.predictor,
                distractors=n,
                datasource_id=source,
                dataset_hash=run.dataset_hash,
                data_fingerprint=run.data_fingerprint,
            )
            .where(EvalRun.summary["counts"]["total"].as_integer() == 50, EvalRun.id <= run.id)
            .order_by(EvalRun.id.desc())
            .limit(1)
        )
        latest = session.scalar(query)
        if latest is None:
            continue
        stage = latest.summary.get("stage") or {}
        acc = latest.summary["execution_accuracy"]
        recall = stage.get("table_recall_at_8")
        if n == 0:
            baseline = acc
        warning = (recall is not None and recall < criteria["min_table_recall_at_8"]) or (
            n == 500
            and baseline is not None
            and acc is not None
            and baseline - acc > criteria["max_accuracy_drop"]
        )
        rows.append(
            dict(
                distractors=n,
                run_id=latest.id,
                accuracy=acc,
                recall=recall,
                strict=stage.get("strict_table_recall_at_8"),
                tokens=stage.get("context_tokens", {}).get("mean"),
                warning=warning,
            )
        )
    return rows


def _markdown(data: dict[str, Any]) -> str:
    lines = [f"# 评测 {data['run_id']} · {data['verdict']}", ""]
    if data["predictor"] == "gold_sql":
        lines.extend(["金标准自比，仅用于验证工具链。", ""])
    lines += [
        f"- {key} `{value}`" for key, value in data.items() if not isinstance(value, (dict, list))
    ]
    for title, values in [
        ("指标", data["summary"]),
        ("分类正确率", data["summary"]["category_accuracy"]),
    ]:
        lines += ["", f"## {title}", "", "| 名称 | 值 |", "|---|---|"]
        lines += [
            f"| {key} | {json.dumps(value, ensure_ascii=False)} |"
            for key, value in values.items()
            if key != "category_accuracy"
        ]
    lines += ["", "## 失败题", "", "| 题号 | 分类 | 原因 | trace_id |", "|---|---|---|---|"]
    for f in data["failures"]:
        lines.append(f"| {f['id']} | {f['category']} | {f['reason']} | {f['trace_id']} |")
    lines += [
        "",
        "## 与上次可比运行对照",
        "",
        f"- 新失败 {data['changes']['new_failures']}",
        f"- 新通过 {data['changes']['new_passes']}",
        "",
        "## 规模曲线",
        "",
        "| N | 运行 | 准确率 | recall@8 | strict@8 | 平均上下文 token |",
        "|---|---|---|---|---|---|",
    ]
    for row in data["scale"]:
        mark = "🔴" if row["warning"] else ""
        lines.append(
            f"| {mark}{row['distractors']} | {row['run_id']} | {row['accuracy']} | "
            f"{row['recall']} | {row['strict']} | {row['tokens']} |"
        )
    return "\n".join(lines) + "\n"


def write_report(run_id: int, output: Path, scale: dict[str, Any]) -> Path:
    with session_scope() as session:
        run = session.get(EvalRun, run_id)
        if run is None or not run.summary:
            raise ValueError("no report for this run")
        previous = session.scalar(
            select(EvalRun.id)
            .filter_by(
                status="COMPLETED",
                datasource_id=run.datasource_id,
                target=run.target,
                dataset_hash=run.dataset_hash,
                data_fingerprint=run.data_fingerprint,
            )
            .where(EvalRun.id < run.id)
            .order_by(EvalRun.id.desc())
            .limit(1)
        )
        results = _results(session, run.id)
        data = dict(
            run_id=run_id,
            target=run.target,
            datasource_id=run.datasource_id,
            dataset_hash=run.dataset_hash,
            data_fingerprint=run.data_fingerprint,
            release_id=run.release_id,
            predictor=run.predictor,
            git_commit=run.git_commit,
            status=run.status,
            verdict=run.verdict,
            summary=run.summary,
            previous_run_id=previous,
            changes=_changes(results, _results(session, previous) if previous else {}),
            scale=_scale(session, run, scale),
            failures=[
                dict(
                    id=r.question_id,
                    category=r.category,
                    trace_id=r.trace_id,
                    reason=r.error_category or r.compare_reason or r.actual_behavior,
                )
                for r in results.values()
                if r.result_match is False
            ],
        )
    folder = output / str(run_id)
    folder.mkdir(exist_ok=True, parents=True)
    (folder / "report.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (folder / "report.md").write_text(_markdown(data), encoding="utf-8")
    return folder
