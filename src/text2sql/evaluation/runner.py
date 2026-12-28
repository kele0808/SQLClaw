"""Offline evaluation against one pinned release and one fixture fingerprint."""

import time
from collections.abc import Sequence
from contextlib import ExitStack
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from text2sql.core.config import get_settings
from text2sql.core.revision import git_commit
from text2sql.db.system import session_scope
from text2sql.evaluation import metrics
from text2sql.evaluation.comparison import CompareOptions, CompareResult, compare_results
from text2sql.evaluation.dataset import DEFAULT_DIR, AcceptanceQuestion, Target, load_dataset
from text2sql.evaluation.executor import FixtureExecutor, fingerprint
from text2sql.evaluation.models import EvalResult, EvalRun
from text2sql.evaluation.oracles import check_oracles
from text2sql.evaluation.predictors.base import EvalItem, Prediction, Predictor, RunContext
from text2sql.evaluation.predictors.gold_sql import GoldSqlPredictor
from text2sql.evaluation.report import REPORT_DIR, write_report
from text2sql.jobs.worker import current_job_lease_lost
from text2sql.metadata.catalog.repository import load_snapshot
from text2sql.metadata.release import get_active_release_id, get_release
from text2sql.observability.trace_context import (
    get_trace_id,
    new_trace_id,
    reset_trace_id,
    set_trace_id,
)
from text2sql.planner.query_ir import QueryIR
from text2sql.release.runtime import current_versions


def score_ir(expected: dict[str, Any] | None, predicted: dict[str, Any] | None) -> dict[str, bool]:
    """Score only annotated fields, after applying the same IR defaults to both sides."""
    if not expected or predicted is None:
        return {}
    keys = {
        "metrics": "metrics",
        "dimensions": "dimensions",
        "time_range": "time",
        "filters": "filters",
    }
    try:
        gold = QueryIR.model_validate(expected)
        actual = QueryIR.model_validate(predicted)
    except ValidationError:
        # Invalid predictions cannot receive perfect scores just because
        # their raw JSON happens to share some fields with an annotation.
        return {name: False for key, name in keys.items() if key in expected}
    return {
        name: getattr(gold, key) == getattr(actual, key)
        for key, name in keys.items()
        if key in expected
    }


def _evaluate(
    q: AcceptanceQuestion,
    run: EvalRun,
    target: Target,
    predictor: Predictor,
    executor: FixtureExecutor,
) -> EvalResult:
    started = time.monotonic()
    trace = new_trace_id()
    token = set_trace_id(trace)
    comparison: CompareResult | None = None
    issues = None
    match: bool | None = None
    pred = Prediction("SKIPPED")
    try:
        if target in q.targets and (
            q.category != "multi_turn" or predictor.name in {"gold_ir", "agent"}
        ):
            gold = (
                executor.execute(q.tenant_id, q.sql_for(target))
                if q.expected_behavior == "ANSWER"
                else None
            )
            context = RunContext(
                run.datasource_id,
                run.release_id,
                q.as_of,
                q.tenant_id,
                run.distractors,
                run.data_fingerprint,
            )
            pred = predictor.predict(EvalItem(q, target), context)
            match = pred.behavior == q.expected_behavior
            if pred.behavior == "ANSWER":
                # Only offline baselines may return SQL alone. A missing agent
                # result must never reroute candidate SQL to fixture credentials.
                actual = pred.result
                if actual is None:
                    if predictor.name == "agent" or pred.plan_mode == "FALLBACK_SQL":
                        raise ValueError("agent prediction missing gateway result")
                    actual = executor.execute(q.tenant_id, pred.sql)
                if gold is not None:
                    comparison = compare_results(
                        gold, actual, CompareOptions(**q.compare.model_dump())
                    )
                    match = comparison.match
                    issues = check_oracles(q.oracles, gold, actual, comparison.column_mapping)
            elif pred.behavior == "CLARIFY":
                match = match and pred.clarification_type == q.expected_clarification
            elif pred.behavior == "SKIPPED":
                match = None
    except Exception as exc:
        # Driver errors can contain literals or whole rows. Persist only the class.
        pred = replace(pred, behavior="ERROR", error_category=type(exc).__name__)
        match = False
    finally:
        reset_trace_id(token)
    scores = score_ir(q.expected_ir, pred.ir)
    return EvalResult(
        run_id=run.id,
        question_id=q.id,
        category=q.category,
        expected_behavior=q.expected_behavior,
        actual_behavior=pred.behavior,
        plan_mode=pred.plan_mode,
        sql=pred.sql,
        result_match=match,
        compare_reason=comparison.reason if comparison else None,
        inflated=bool(comparison and comparison.inflated),
        ir_field_scores=scores or None,
        assumption_label_present=bool(pred.assumption_label),
        clarification_type=pred.clarification_type,
        error_category=pred.error_category,
        query_id=pred.query_id,
        trace_id=pred.trace_id or trace,
        elapsed_ms=pred.elapsed_ms or round((time.monotonic() - started) * 1000),
        llm_input_tokens=pred.llm_input_tokens,
        llm_output_tokens=pred.llm_output_tokens,
        candidate_agreement=pred.candidate_agreement,
        llm_calls=pred.llm_calls,
        context_tokens=pred.context_tokens,
        oracle_violations=issues,
        **metrics.stage_fields(q, pred, match, scores),
    )


def _check_lease() -> None:
    if current_job_lease_lost():
        raise RuntimeError("job lease lost")


def run(
    *,
    target: Target,
    release_id: int | None = None,
    predictor: Predictor | None = None,
    root: Path = DEFAULT_DIR,
    output: Path = REPORT_DIR,
    questions: Sequence[str] | None = None,
    allow_partial: bool = False,
    distractors: int = 0,
    requested_by: str = "cli",
) -> EvalRun:
    if distractors < 0:
        raise ValueError("negative distractor count")
    predictor = predictor or GoldSqlPredictor()
    source = get_settings().datasource_id
    if distractors:
        source += f"__d{distractors}"
    with session_scope() as session:
        if release_id is None:
            release_id = get_active_release_id(session, source)
        if release_id is None:
            raise ValueError("no active release")
        release = get_release(session, release_id)
        if release.datasource_id != source:
            raise ValueError("release belongs to another datasource")
        snap = load_snapshot(session, release.snapshot_id)
        if snap.target_key() != target:
            raise ValueError("target differs from snapshot")
    dataset = load_dataset(root, tables=[t.name for t in snap.tables], allow_partial=allow_partial)
    selected = [q for q in dataset.questions if questions is None or q.id in questions]
    if not selected or questions is not None and len(selected) != len(questions):
        raise ValueError("unknown, empty or repeated question selection")
    criteria = yaml.safe_load((root / "criteria.yaml").read_text(encoding="utf-8"))
    record = EvalRun(
        dataset_name=root.name,
        dataset_hash=dataset.digest,
        data_fingerprint=fingerprint(target),
        target=target,
        datasource_id=source,
        release_id=release_id,
        predictor=predictor.name,
        git_commit=git_commit(),
        status="RUNNING",
        summary={},
        verdict="NOT_EVALUATED",
        requested_by=requested_by,
        trace_id=get_trace_id() or new_trace_id(),
        distractors=distractors,
    )
    _check_lease()
    with session_scope() as session:
        session.add(record)
    results = []
    try:
        # Persist RUNNING first so a misconfigured worker supersedes any older PASS.
        runtime = current_versions() if predictor.name == "agent" else None
        if runtime and not runtime.matches(release.prompt_version, release.model_version):
            raise ValueError("agent runtime version mismatch")
        # Never keep a system database transaction open during inference or MySQL I/O.
        with ExitStack() as stack:
            executor = FixtureExecutor(stack, target)
            for q in selected:
                _check_lease()
                item = _evaluate(q, record, target, predictor, executor)
                with session_scope() as session:
                    _check_lease()
                    session.add(item)
                results.append(item)
        summary = metrics.summarize(results, dataset)
        summary["distractors"] = distractors
        status = "COMPLETED" if fingerprint(target) == record.data_fingerprint else "INVALID"
        if runtime:
            summary["runtime"] = asdict(runtime)
            if current_versions() != runtime:
                status = "INVALID"
        reviewed = sum(q.status == "REVIEWED" for q in selected)
        with session_scope() as session:
            _check_lease()
            session.add(record)
            record.summary = summary
            record.status = status
            record.verdict = metrics.verdict(summary, criteria, status, reviewed)
            record.finished_at = datetime.now(UTC)
    except Exception:
        with session_scope() as session:
            session.add(record)
            record.status = "FAILED"
            record.verdict = "NOT_EVALUATED"
            record.finished_at = datetime.now(UTC)
        raise
    write_report(record.id, output, criteria["scale"])
    return record
