"""Gated release transitions. The caller owns the transaction and its commit."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from text2sql.core.config import get_settings
from text2sql.core.errors import RELEASE_GATE_FAILED, AppError
from text2sql.db.business import get_business_engine
from text2sql.evaluation.models import EvalResult, EvalRun
from text2sql.graph.loader import compatible_types
from text2sql.llm.base import get_llm_provider
from text2sql.llm.prompts import prompt_version
from text2sql.metadata.catalog.models import (
    MetadataDatasource,
    MetadataRelease,
    MetadataReleasePointer,
    MetadataStaleMark,
)
from text2sql.metadata.catalog.repository import latest_snapshot_id, load_snapshot, save_snapshot
from text2sql.metadata.collector.mysql import collect_snapshot
from text2sql.metadata.release import get_active_release_id, get_release, move_pointer
from text2sql.metadata.snapshot import SchemaSnapshot
from text2sql.metadata.stale import mark_stale, resolve_stale
from text2sql.release.bundle import ReleaseBundle, load_bundle
from text2sql.semantic.catalog import Key


@dataclass(frozen=True)
class PublishReport:
    release_id: int
    eval_run_id: int
    regressions: tuple[str, ...]
    resolved_marks: tuple[int, ...]


@dataclass(frozen=True)
class RollbackReport:
    release_id: int
    snapshot_id: int
    incompatible: tuple[Key, ...]


def _failure(message: str) -> AppError:
    return AppError(RELEASE_GATE_FAILED, message, 409)


def _lock_source(session: Session, source: str, actor: str, reason: str) -> None:
    if not actor.strip() or len(actor) > 128 or not reason.strip():
        raise _failure("需要操作人和操作原因")
    # Collection and model configuration belong to the configured source only.
    if source != get_settings().datasource_id or not session.get(
        MetadataDatasource, source, with_for_update=True
    ):
        raise _failure("数据源不匹配")


def _bundle(session: Session, rid: int) -> ReleaseBundle:
    try:
        return load_bundle(session, rid)
    except (AppError, ValueError) as exc:
        raise _failure("发布组件缺失或不匹配") from exc


def _latest_agent(session: Session, rid: int) -> EvalRun | None:
    # Filter on identity only. Filtering on PASS would hide a newer failed run.
    return session.scalar(
        select(EvalRun)
        .filter_by(release_id=rid, predictor="agent")
        .order_by(EvalRun.id.desc())
        .limit(1)
    )


def _scores(session: Session, run_id: int) -> dict[str, bool | None]:
    return {
        q: match
        for q, match in session.execute(
            select(EvalResult.question_id, EvalResult.result_match).filter_by(run_id=run_id)
        )
    }


def _regressions(session: Session, run: EvalRun) -> tuple[str, ...]:
    scores = _scores(session, run.id)
    if not any(v is not None for v in scores.values()):
        raise _failure("缺少逐题评测结果")
    active = get_active_release_id(session, run.datasource_id)
    if active is None:
        return ()
    # Pin the baseline to the published evidence. Development activations
    # predate that binding and may have no agent evaluation at all.
    baseline = get_release(session, active).eval_run_id
    if baseline is None:
        prior = _latest_agent(session, active)
        if not prior or prior.status != "COMPLETED":
            return ()
        baseline = prior.id
    passed = {q for q, ok in _scores(session, baseline).items() if ok}
    if any(scores.get(q) is None for q in passed):
        raise _failure("原通过题缺少可比较的结果")
    return tuple(sorted(q for q in passed if not scores[q]))


def publish_release(
    session: Session,
    release_id: int,
    *,
    actor: str,
    reason: str,
    regression_note: str | None = None,
) -> PublishReport:
    source = get_release(session, release_id).datasource_id
    _lock_source(session, source, actor, reason)
    row = session.get(MetadataRelease, release_id, with_for_update=True, populate_existing=True)
    if not row or row.status != "CANDIDATE":
        raise _failure("只能发布候选版本")
    if row.snapshot_id != latest_snapshot_id(session, source):
        raise _failure("已有新快照，请重新构建候选版本")
    bundle = _bundle(session, release_id)
    provider = get_llm_provider(get_settings())
    if (
        row.prompt_version != prompt_version()
        or row.model_version != f"{provider.name}:{provider.model}"
    ):
        raise _failure("提示词或模型版本不匹配")
    run = _latest_agent(session, release_id)
    if (
        not run
        or run.datasource_id != source
        or run.target != bundle.snapshot.target_key()
        or run.distractors
        or run.status != "COMPLETED"
        or run.verdict != "PASS"
    ):
        raise _failure("需要对应目标库的 agent 评测通过")
    regressions = _regressions(session, run)
    if regressions:
        if not regression_note or not regression_note.strip():
            raise _failure("需要说明退化题 " + ", ".join(regressions))
        reason += f"\n退化题 {', '.join(regressions)}：{regression_note.strip()}"

    # Snapshot validation covers automatic marks known at build time only.
    marks = tuple(
        session.scalars(
            select(MetadataStaleMark.id)
            .filter_by(datasource_id=source, resolved_at=None)
            .where(
                MetadataStaleMark.source.in_(("SCHEMA_DIFF", "EXECUTION_DRIFT")),
                MetadataStaleMark.last_seen_at <= row.created_at,
            )
            .order_by(MetadataStaleMark.id)
            .with_for_update()
        )
    )
    row.evaluation_status = "PASSED"
    row.eval_run_id = run.id
    session.flush()
    move_pointer(
        session,
        datasource_id=source,
        release_id=release_id,
        action="PUBLISH",
        actor=actor,
        reason=reason,
    )
    for mid in marks:
        resolve_stale(session, mid, resolved_by=actor, note=f"resolved by release {release_id}")
    return PublishReport(release_id, run.id, regressions, marks)


def _incompatible(bundle: ReleaseBundle, live: SchemaSnapshot) -> tuple[Key, ...]:
    # Unused edges, default filters and annotations may have physical
    # dependencies outside the metric/dimension dependency graph.
    deps = {dep for group in bundle.semantic.dependencies().values() for dep in group}
    for edge in bundle.join_graph.all_edges():
        for end in (edge.from_, edge.to):
            deps.update(("COLUMN", f"{end.table}.{col}") for col in end.columns)
    defs = bundle.semantic.definitions()
    for table, filters in defs.defaults.default_filters.items():
        deps.add(("TABLE", table))
        deps.update(("COLUMN", f"{table}.{item.column}") for item in filters)
    for example in defs.examples:
        deps.update(bundle.semantic.example_dependencies(example.id))
    deps.update(("COLUMN", key) for key in defs.columns)
    deps.update(("COLUMN", enum.column) for enum in defs.enums)
    deps.update(("TABLE", key.partition(".")[0]) for kind, key in tuple(deps) if kind == "COLUMN")
    invalid: list[Key] = []
    for kind, key in sorted(deps):
        if kind == "TABLE":
            old = bundle.snapshot.table(key)
            new = live.table(key)
            if not old or not new or old.object_uuid != new.object_uuid:
                invalid.append((kind, key))
        elif kind == "COLUMN":
            table, _, name = key.partition(".")
            before = bundle.snapshot.column(table, name)
            after = live.column(table, name)
            if (
                not before
                or not after
                or before.object_uuid != after.object_uuid
                or not compatible_types(before.data_type, after.data_type)
            ):
                invalid.append((kind, key))
    return tuple(invalid)


def rollback_release(
    session: Session,
    *,
    datasource_id: str,
    to_release_id: int | None = None,
    actor: str,
    reason: str,
    force: bool = False,
) -> RollbackReport:
    _lock_source(session, datasource_id, actor, reason)
    pointer = session.get(MetadataReleasePointer, datasource_id, populate_existing=True)
    if not pointer:
        raise _failure("没有活跃版本")
    rid = pointer.previous_release_id if to_release_id is None else to_release_id
    row = (
        session.get(MetadataRelease, rid, populate_existing=True, with_for_update=True)
        if rid
        else None
    )
    if (
        not row
        or row.datasource_id != datasource_id
        or row.status != "PUBLISHED"
        or row.id == pointer.release_id
    ):
        raise _failure("需要同一数据源的历史发布版本")
    bundle = _bundle(session, row.id)
    data = collect_snapshot(get_business_engine(), datasource_id)
    sid = save_snapshot(session, data).snapshot_id
    invalid = _incompatible(bundle, load_snapshot(session, sid))
    if invalid:
        detail = "现场结构不兼容：" + ", ".join(key for _, key in invalid)
        if not force:
            raise _failure(detail)
        reason += "\n强制回滚，" + detail
        for kind, key in invalid:
            mark_stale(
                session,
                datasource_id=datasource_id,
                object_type=kind,
                object_key=key,
                reason_code="ROLLBACK_INCOMPATIBLE",
                detail=f"release {row.id}, snapshot {sid}: {key}",
                source="MANUAL",
                created_by=actor,
            )
    move_pointer(
        session,
        datasource_id=datasource_id,
        release_id=row.id,
        action="ROLLBACK",
        actor=actor,
        reason=reason,
    )
    return RollbackReport(row.id, sid, invalid)
