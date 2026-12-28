"""Releases and the per-datasource release pointer (Spec 02 M6, architecture 5.5).

A complete release pins a snapshot, graph, semantics, prompt and model.
Queries read the pointer once. All public transitions pass their gates
before the single private writer persists the pointer and its event.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from text2sql.core.config import get_settings
from text2sql.core.errors import (
    RELEASE_GATE_REQUIRED,
    RELEASE_INVALID,
    RELEASE_NOT_FOUND,
    AppError,
)
from text2sql.metadata.catalog.models import (
    MetadataDatasource,
    MetadataRelease,
    MetadataReleaseEvent,
    MetadataReleasePointer,
    MetadataSnapshot,
)
from text2sql.observability.trace_context import get_trace_id

PointerAction = Literal["ACTIVATE", "PUBLISH", "ROLLBACK"]


@dataclass(frozen=True)
class ReleaseRecord:
    release_id: int
    datasource_id: str
    snapshot_id: int
    join_graph_version_id: int | None
    semantic_version_id: int | None
    prompt_version: str | None
    model_version: str | None
    db_dialect: str
    db_version: str
    status: str
    evaluation_status: str
    eval_run_id: int | None
    created_at: datetime


def create_release(
    session: Session,
    *,
    datasource_id: str,
    snapshot_id: int,
    join_graph_version_id: int | None = None,
    semantic_version_id: int | None = None,
    prompt_version: str | None = None,
    model_version: str | None = None,
    created_by: str,
    note: str = "",
) -> int:
    snapshot = session.get(MetadataSnapshot, snapshot_id)
    if snapshot is None or snapshot.datasource_id != datasource_id:
        raise AppError(
            RELEASE_INVALID, f"snapshot {snapshot_id} does not belong to {datasource_id}", 409
        )
    release = MetadataRelease(
        datasource_id=datasource_id,
        snapshot_id=snapshot_id,
        join_graph_version_id=join_graph_version_id,
        semantic_version_id=semantic_version_id,
        prompt_version=prompt_version,
        model_version=model_version,
        db_dialect="mysql",
        db_version=snapshot.server_version,
        status="CANDIDATE",
        # PostgreSQL now() is fixed at transaction start, before any earlier drift writes.
        created_at=func.clock_timestamp(),
        evaluation_status="NOT_RUN",
        created_by=created_by,
        note=note,
        trace_id=get_trace_id(),
    )
    session.add(release)
    session.flush()
    return release.id


def get_release(session: Session, release_id: int) -> ReleaseRecord:
    row = session.get(MetadataRelease, release_id)
    if row is None:
        raise AppError(RELEASE_NOT_FOUND, f"release {release_id} not found", 404)
    return ReleaseRecord(
        release_id=row.id,
        datasource_id=row.datasource_id,
        snapshot_id=row.snapshot_id,
        join_graph_version_id=row.join_graph_version_id,
        semantic_version_id=row.semantic_version_id,
        prompt_version=row.prompt_version,
        model_version=row.model_version,
        db_dialect=row.db_dialect,
        db_version=row.db_version,
        status=row.status,
        evaluation_status=row.evaluation_status,
        eval_run_id=row.eval_run_id,
        created_at=row.created_at,
    )


def get_active_release_id(session: Session, datasource_id: str) -> int | None:
    return session.scalar(
        select(MetadataReleasePointer.release_id).where(
            MetadataReleasePointer.datasource_id == datasource_id
        )
    )


def move_pointer(
    session: Session,
    *,
    datasource_id: str,
    release_id: int,
    action: PointerAction,
    actor: str,
    reason: str,
) -> None:
    """Route legacy callers through the same gates as the API and CLI."""
    if action == "ACTIVATE":
        _require_development_activation()
        _write_pointer(
            session,
            datasource_id=datasource_id,
            release_id=release_id,
            action=action,
            actor=actor,
            reason=reason,
        )
        return

    # Import on demand: the publisher loads immutable bundles via this module.
    from text2sql.metadata.publisher import publish_release, rollback_release

    if action == "PUBLISH":
        if get_release(session, release_id).datasource_id != datasource_id:
            raise AppError(RELEASE_INVALID, "发布版本与数据源不匹配", 409)
        publish_release(session, release_id, actor=actor, reason=reason)
    elif action == "ROLLBACK":
        rollback_release(
            session,
            datasource_id=datasource_id,
            to_release_id=release_id,
            actor=actor,
            reason=reason,
        )
    else:
        raise AppError(RELEASE_INVALID, "未知版本操作", 409)


def _write_pointer(
    session: Session,
    *,
    datasource_id: str,
    release_id: int,
    action: PointerAction,
    actor: str,
    reason: str,
) -> None:
    """Persist a checked transition and its event in the caller's transaction."""
    # Lock the datasource row first: it always exists, so concurrent movers queue
    # here even before the pointer row has been inserted for the first time.
    session.execute(
        select(MetadataDatasource.datasource_id)
        .where(MetadataDatasource.datasource_id == datasource_id)
        .with_for_update()
    )
    # A concurrent reviewer can reject a candidate while we wait. Refresh
    # even if this session already has a reference to the candidate.
    release = session.get(MetadataRelease, release_id, with_for_update=True, populate_existing=True)
    if release is None:
        raise AppError(RELEASE_NOT_FOUND, f"release {release_id} not found", 404)
    if release.datasource_id != datasource_id:
        raise AppError(
            RELEASE_INVALID, f"release {release_id} does not belong to {datasource_id}", 409
        )
    if release.status == "REJECTED":
        raise AppError(RELEASE_INVALID, f"release {release_id} is REJECTED", 409)

    pointer = session.get(
        MetadataReleasePointer, datasource_id, with_for_update=True, populate_existing=True
    )
    if pointer is None:
        from_release_id = None
        session.add(
            MetadataReleasePointer(
                datasource_id=datasource_id, release_id=release_id, updated_by=actor
            )
        )
    else:
        from_release_id = pointer.release_id
        pointer.previous_release_id = pointer.release_id
        pointer.release_id = release_id
        pointer.updated_by = actor
        pointer.updated_at = func.now()
    session.add(
        MetadataReleaseEvent(
            datasource_id=datasource_id,
            from_release_id=from_release_id,
            to_release_id=release_id,
            action=action,
            actor=actor,
            reason=reason,
            trace_id=get_trace_id(),
        )
    )
    release.status = "PUBLISHED"
    session.flush()


def _require_development_activation() -> None:
    if get_settings().env == "prod":
        raise AppError(
            RELEASE_GATE_REQUIRED, "production releases must go through gated publish", 409
        )


def activate_release(session: Session, release_id: int, *, actor: str, reason: str) -> None:
    """Ungated activation for weeks 1-5; production must use Spec 09's gated publish."""
    _require_development_activation()
    release = get_release(session, release_id)
    move_pointer(
        session,
        datasource_id=release.datasource_id,
        release_id=release_id,
        action="ACTIVATE",
        actor=actor,
        reason=reason,
    )
