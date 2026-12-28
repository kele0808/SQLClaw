"""Reconcile derived events against the active release under the datasource lock."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from text2sql.core.errors import AppError
from text2sql.metadata.catalog.models import MetadataDatasource, MetadataStaleMark
from text2sql.metadata.catalog.repository import latest_snapshot_id, load_snapshot
from text2sql.metadata.evolution.diff import RenameMapping, SchemaChange, diff_snapshots
from text2sql.metadata.evolution.impact import ImpactReport, combine, impact_by_event
from text2sql.metadata.evolution.models import MetadataChangeEvent, MetadataRenameMapping
from text2sql.metadata.release import get_active_release_id, get_release
from text2sql.metadata.stale import mark_stale
from text2sql.observability.trace_context import get_trace_id
from text2sql.release.bundle import load_bundle


@dataclass(frozen=True)
class DiffResult:
    snapshot_id: int
    unchanged: bool
    changes: tuple[SchemaChange, ...] = ()
    impact: ImpactReport = ImpactReport((), ())


def _pair(session: Session, source: str) -> tuple[int, int, int] | None:
    # save_snapshot takes the same row lock. Manual recomputation and rename
    # confirmation must not race a second writer on this datasource.
    session.get(MetadataDatasource, source, with_for_update=True)
    rid = get_active_release_id(session, source)
    latest = latest_snapshot_id(session, source)
    if rid is None or latest is None:
        return None
    return rid, get_release(session, rid).snapshot_id, latest


def confirm_rename(session: Session, source: str, mapping: RenameMapping, actor: str) -> None:
    pair = _pair(session, source)
    if not pair or not actor.strip() or len(actor) > 128:
        raise AppError("RENAME_INVALID", "需要活跃版本和审核人", 422)
    _, start, end = pair
    kind = mapping.object_type
    # A recreated name has both events. The diff pairs it by name first,
    # so accepting either half as a rename would record an unusable mapping.
    endpoints = session.execute(
        select(MetadataChangeEvent.kind, MetadataChangeEvent.object_key)
        .filter_by(
            datasource_id=source,
            from_snapshot_id=start,
            to_snapshot_id=end,
            object_type=kind,
            superseded=False,
        )
        .where(MetadataChangeEvent.object_key.in_((mapping.old_key, mapping.new_key)))
    )
    removed, added = set(), set()
    for event_kind, key in endpoints:
        if event_kind == kind + "_REMOVED":
            removed.add(key)
        elif event_kind == kind + "_ADDED":
            added.add(key)
    if (
        mapping.old_key == mapping.new_key
        or removed != {mapping.old_key}
        or added != {mapping.new_key}
        or (
            kind == "COLUMN"
            and mapping.old_key.partition(".")[0] != mapping.new_key.partition(".")[0]
        )
    ):
        raise AppError("RENAME_INVALID", "需要唯一的删除和新增配对，同名重建不可映射", 422)
    for row in _mappings(session, source, start, end):
        if row.object_type == kind and (
            row.old_key == mapping.old_key or row.new_key == mapping.new_key
        ):
            raise AppError("RENAME_CONFLICT", "映射已存在", 409)
    session.add(
        MetadataRenameMapping(
            datasource_id=source,
            from_snapshot_id=start,
            to_snapshot_id=end,
            object_type=kind,
            old_key=mapping.old_key,
            new_key=mapping.new_key,
            created_by=actor,
        )
    )


def _mappings(session: Session, source: str, start: int, end: int) -> list[RenameMapping]:
    return [
        RenameMapping(r.object_type, r.old_key, r.new_key)
        for r in session.scalars(
            select(MetadataRenameMapping).filter_by(
                datasource_id=source, from_snapshot_id=start, to_snapshot_id=end
            )
        )
    ]


def _superseded_removals(session: Session, event: MetadataChangeEvent) -> set[int]:
    """Look up the rename's prior evidence once for all affected dependencies."""
    if not event.kind.endswith("_RENAMED"):
        return set()
    return set(
        session.scalars(
            select(MetadataChangeEvent.id).filter_by(
                datasource_id=event.datasource_id,
                from_snapshot_id=event.from_snapshot_id,
                to_snapshot_id=event.to_snapshot_id,
                kind=event.object_type + "_REMOVED",
                object_key=event.object_key,
                superseded=True,
            )
        )
    )


def _record_impact(
    session: Session, event: MetadataChangeEvent, report: ImpactReport, actor: str
) -> None:
    detail = f"#{event.id} {event.kind} {event.object_key}"
    if event.kind.endswith("_RENAMED") and event.after:
        detail += f" → {event.after['key']}，请更新语义定义"
    replaced = _superseded_removals(session, event)
    for item in report.items:
        mark = session.scalar(
            select(MetadataStaleMark)
            .filter_by(
                datasource_id=event.datasource_id,
                object_type=item.object_type,
                object_key=item.object_key,
                resolved_at=None,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if mark:
            # Repair old references on replay even if the detail was already appended.
            if mark.change_event_id in replaced:
                mark.change_event_id = event.id
                # A manual hold can outlive its original automatic diagnosis.
                if mark.source == "SCHEMA_DIFF":
                    mark.reason_code = item.reason_code
                session.flush()
            if detail in mark.detail.splitlines():
                continue
        mark_stale(
            session,
            datasource_id=event.datasource_id,
            object_type=item.object_type,
            object_key=item.object_key,
            reason_code=item.reason_code,
            source="SCHEMA_DIFF",
            detail=detail,
            created_by=actor,
            change_event_id=event.id,
        )
        if mark:
            session.expire(mark)


def reconcile(session: Session, source: str, actor: str) -> DiffResult:
    pair = _pair(session, source)
    if not pair:
        raise AppError("NO_ACTIVE_RELEASE", "请先激活版本", 409)
    rid, start, end = pair
    old = load_snapshot(session, start)
    new = load_snapshot(session, end)
    changes = diff_snapshots(old, new, _mappings(session, source, start, end))
    release = get_release(session, rid)
    bundle = load_bundle(session, rid) if release.semantic_version_id is not None else None
    reports = impact_by_event(changes, old, bundle)
    previous = list(
        session.scalars(
            select(MetadataChangeEvent).filter_by(
                datasource_id=source, from_snapshot_id=start, to_snapshot_id=end, superseded=False
            )
        )
    )
    events = []
    for change, report in zip(changes, reports, strict=True):
        event = next(
            (
                e
                for e in previous
                if e.kind == change.kind
                and e.object_type == change.object_type
                and e.object_key == change.object_key
                and e.before == change.before
                and e.after == change.after
            ),
            None,
        )
        if event:
            previous.remove(event)
        else:
            event = MetadataChangeEvent(
                datasource_id=source,
                from_snapshot_id=start,
                to_snapshot_id=end,
                kind=change.kind,
                object_type=change.object_type,
                object_key=change.object_key,
                before=change.before,
                after=change.after,
                trace_id=get_trace_id(),
            )
            session.add(event)
        event.breaking = bool(report.items)
        events.append(event)
    for removed in previous:
        removed.superseded = True
    session.flush()
    for event, report in zip(events, reports, strict=True):
        _record_impact(session, event, report, actor)
    return DiffResult(end, start == end, tuple(changes), combine(reports))
