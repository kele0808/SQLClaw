"""Spec 10. Recheck the active release even when collection reuses a snapshot."""

import logging
import re
from typing import Any

from sqlalchemy import Date, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from text2sql.core.config import get_settings
from text2sql.core.errors import NOT_FOUND, VALIDATION_ERROR, AppError
from text2sql.db.models import Job
from text2sql.db.system import session_scope
from text2sql.jobs.queue import NonRetryableJobError, enqueue
from text2sql.jobs.worker import current_job_claim, register
from text2sql.metadata.evolution.models import MetadataReconciliation as Check
from text2sql.metadata.evolution.models import MetadataRenameMapping
from text2sql.metadata.evolution.store import reconcile
from text2sql.metadata.jobs import VALUE_INDEX_KIND, protect_database_errors, sync_transaction
from text2sql.metadata.release import get_active_release_id, get_release
from text2sql.observability.trace_context import (
    get_trace_id,
    new_trace_id,
    reset_trace_id,
    set_trace_id,
)

KIND = "metadata.reconcile"
logger = logging.getLogger(__name__)


def submit(session: Session, *, request_id: str | None = None) -> int:
    """Deduplicate scheduled requests by database UTC date and manual ones by ID."""
    source = get_settings().datasource_id
    if request_id is None:
        trigger = "DAILY"
        key = str(session.execute(select(func.timezone("UTC", func.now()).cast(Date))).scalar_one())
    else:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", request_id):
            raise AppError(
                VALIDATION_ERROR, "请求编号须为 1 到 128 位字母数字或 ._-，以字母数字开头", 422
            )
        trigger, key = "MANUAL", request_id

    # A duplicate must leave no orphan job. Rolling back just this savepoint
    # lets the caller continue using the surrounding transaction.
    with session.begin_nested() as pending:
        # External schedulers may submit without an existing CLI trace.
        trace = get_trace_id() or new_trace_id()
        token = set_trace_id(trace)
        try:
            job_id = enqueue(session, KIND, {"datasource_id": source})
        finally:
            reset_trace_id(token)
        inserted = session.scalar(
            insert(Check)
            .values(
                job_id=job_id,
                datasource_id=source,
                trigger=trigger,
                request_key=key,
                trace_id=trace,
            )
            .on_conflict_do_nothing(constraint="uq_reconcile_key")
            .returning(Check.job_id)
        )
        if inserted is not None:
            return job_id
        pending.rollback()
    return session.execute(
        select(Check.job_id).filter_by(datasource_id=source, trigger=trigger, request_key=key)
    ).scalar_one()


def describe(session: Session, job_id: int) -> str:
    row = session.execute(
        select(Check, Job)
        .join(Job, Check.job_id == Job.id)
        .where(Check.job_id == job_id, Check.datasource_id == get_settings().datasource_id)
    ).one_or_none()
    if row is None:
        raise AppError(NOT_FOUND, "对账任务不存在", 404)
    check, job = row
    return (
        f"job_id={job.id} status={job.status} attempts={job.attempts} "
        f"outcome={check.outcome or 'UNFINISHED'} trigger={check.trigger} "
        f"release_id={check.release_id} from_snapshot={check.from_snapshot_id} "
        f"to_snapshot={check.to_snapshot_id} mapping_ids={check.mapping_ids} "
        f"changes={check.change_count} stale={check.stale_count} examples={check.example_count} "
        f"created_at={check.created_at} finished_at={check.finished_at} trace_id={check.trace_id}"
    )


def _analyze(session: Session, check: Check, snapshot_id: int) -> None:
    source = check.datasource_id
    check.to_snapshot_id = snapshot_id
    rid = get_active_release_id(session, source)
    if rid is None:
        check.outcome = "NO_ACTIVE_RELEASE"
        return
    check.release_id = rid
    check.from_snapshot_id = get_release(session, rid).snapshot_id
    # The sync transaction holds the same source lock as rename and publish.
    check.mapping_ids = list(
        session.scalars(
            select(MetadataRenameMapping.id)
            .filter_by(
                datasource_id=source,
                from_snapshot_id=check.from_snapshot_id,
                to_snapshot_id=snapshot_id,
            )
            .order_by(MetadataRenameMapping.id)
        )
    )
    result = reconcile(session, source, "reconcile")
    check.change_count = len(result.changes)
    check.stale_count = len({(i.object_type, i.object_key) for i in result.impact.items})
    check.example_count = len({key for key, _ in result.impact.affected_examples})
    check.outcome = "CHECKED"


def _run(source: str, job_id: int, attempt: int) -> None:
    with session_scope() as session:
        request = session.get(Check, job_id)
        if not request or request.datasource_id != source:
            raise NonRetryableJobError("unbound reconciliation request")
        if request.finished_at is not None:
            return  # Result committed, but the queue acknowledgement was lost.

    with sync_transaction(source) as (session, _, saved):
        check = session.get(Check, job_id, with_for_update=True)
        if not check or check.datasource_id != source or check.finished_at is not None:
            # Another attempt finished during collection. Roll back our sample.
            raise RuntimeError("reconciliation claim changed during collection")
        _analyze(session, check, saved.snapshot_id)
        if not saved.unchanged:
            enqueue(
                session, VALUE_INDEX_KIND, {"datasource_id": source, "requested_by": "reconcile"}
            )
        # Lock only at commit time so the heartbeat can renew during analysis.
        owner = session.scalar(
            select(Job.id)
            .filter_by(id=job_id, kind=KIND, attempts=attempt, status="running")
            .where(Job.locked_until > func.clock_timestamp())
            .with_for_update()
        )
        if owner is None:
            raise RuntimeError("reconciliation lease lost")
        check.finished_at = func.clock_timestamp()
    logger.info(
        "metadata_reconciled",
        extra={
            "job_id": job_id,
            "snapshot_id": saved.snapshot_id,
            "changes": check.change_count,
            "stale": check.stale_count,
        },
    )


@register(KIND)
def handle_reconciliation(payload: dict[str, Any]) -> None:
    source = get_settings().datasource_id
    if payload != {"datasource_id": source}:
        raise NonRetryableJobError("invalid reconciliation payload")
    with protect_database_errors():
        _run(source, *current_job_claim())
