"""Metadata queue jobs (Spec 02 M8, M10).

* `metadata.sync`: collect the business schema and save a snapshot.
* `metadata.value_index`: rebuild the value index from the latest snapshot.
"""

import logging
import time
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from text2sql.core.config import get_settings
from text2sql.core.errors import INTERNAL_ERROR, METADATA_SNAPSHOT_NOT_FOUND, AppError
from text2sql.db.business import get_business_engine
from text2sql.db.system import session_scope
from text2sql.jobs.queue import NonRetryableJobError
from text2sql.jobs.worker import current_job_lease_lost, register
from text2sql.metadata.catalog.repository import (
    SaveResult,
    latest_snapshot_id,
    load_snapshot,
    save_snapshot,
)
from text2sql.metadata.catalog.value_store import save_value_build
from text2sql.metadata.collector.mysql import collect_snapshot
from text2sql.metadata.collector.values import collect_values, live_row_estimates
from text2sql.metadata.release import get_active_release_id, get_release
from text2sql.metadata.snapshot import SnapshotData
from text2sql.metadata.value_index import plan_value_columns
from text2sql.release.bundle import load_bundle

logger = logging.getLogger(__name__)

SYNC_KIND = "metadata.sync"
VALUE_INDEX_KIND = "metadata.value_index"


@dataclass(frozen=True)
class SyncResult:
    snapshot_id: int
    unchanged: bool
    table_count: int
    column_count: int
    flagged_comment_count: int


@dataclass(frozen=True)
class ValueIndexResult:
    build_id: int
    snapshot_id: int
    indexed_column_count: int
    skipped_column_count: int
    value_count: int


def _check_lease() -> None:
    """Abort the transaction if a different worker owns this job now."""
    if current_job_lease_lost():
        raise RuntimeError("job lease lost")


@contextmanager
def sync_transaction(source: str) -> Iterator[tuple[Session, SnapshotData, SaveResult]]:
    """Collect outside PostgreSQL and commit only against the observed snapshot."""
    _check_lease()
    with session_scope() as session:
        baseline = latest_snapshot_id(session, source)
    data = collect_snapshot(get_business_engine(), source)
    with session_scope() as session:
        _check_lease()
        saved = save_snapshot(session, data, expected_latest=baseline)
        # Diff, stale marks and dependent jobs share the snapshot's transaction.
        yield session, data, saved
        _check_lease()


def run_sync(requested_by: str) -> SyncResult:
    datasource_id = get_settings().datasource_id
    started = time.perf_counter()
    logger.info(
        "metadata_sync_started",
        extra={"datasource_id": datasource_id, "requested_by": requested_by},
    )
    with sync_transaction(datasource_id) as (_, data, saved):
        result = SyncResult(
            snapshot_id=saved.snapshot_id,
            unchanged=saved.unchanged,
            table_count=len(data.tables),
            column_count=sum(len(t.columns) for t in data.tables),
            flagged_comment_count=sum(
                bool(t.comment_flags) + sum(bool(c.comment_flags) for c in t.columns)
                for t in data.tables
            ),
        )
    logger.info(
        "metadata_sync_finished",
        extra={
            "datasource_id": datasource_id,
            "snapshot_id": result.snapshot_id,
            "unchanged": result.unchanged,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        },
    )
    return result


def run_value_index(
    requested_by: str, *, include: Collection[str] = (), exclude: Collection[str] = ()
) -> ValueIndexResult:
    """Plan columns from the latest snapshot, read their values, save one build.

    Row estimates are read live first: an unchanged schema keeps an old
    snapshot, so its `row_estimate` can be far out of date (Spec 02 4.11).
    The business reads happen outside any system-DB transaction; the build is
    written in one short transaction at the end.
    """
    settings = get_settings()
    datasource_id = settings.datasource_id
    started = time.perf_counter()
    with session_scope() as session:
        snapshot_id = latest_snapshot_id(session, datasource_id)
        if snapshot_id is None:
            raise AppError(METADATA_SNAPSHOT_NOT_FOUND, f"no snapshot for {datasource_id}", 404)
        snapshot = load_snapshot(session, snapshot_id)
        declared: dict[str, tuple[str, ...]] = {}
        active = get_active_release_id(session, datasource_id)
        if active and get_release(session, active).semantic_version_id is not None:
            bundle = load_bundle(session, active)
            hard_include, hard_exclude = bundle.semantic.value_index_args()
            exclude = set(exclude).union(hard_exclude)
            if bundle.snapshot.snapshot_id == snapshot_id:
                include = set(include).union(hard_include)
                declared = {
                    k: v for k, v in bundle.semantic.declared_values().items() if k not in exclude
                }
    engine = get_business_engine()
    row_estimates = live_row_estimates(
        engine, snapshot.database_name, server_version=snapshot.server.version
    )
    decisions = plan_value_columns(
        snapshot.tables,
        tenant_column=settings.value_index_tenant_column or None,
        max_rows=settings.value_index_max_rows,
        include=include,
        exclude=exclude,
        row_estimates=row_estimates,
    )
    collected = collect_values(
        engine,
        [d for d in decisions if d.key not in declared],
        max_distinct=settings.value_index_max_distinct,
        max_length=settings.value_index_max_value_length,
        timeout_ms=settings.value_index_timeout_ms,
        before_column=_check_lease,
    )
    with session_scope() as session:
        _check_lease()
        build_id = save_value_build(
            session,
            datasource_id=datasource_id,
            snapshot_id=snapshot_id,
            decisions=decisions,
            collected=collected,
            declared_values=declared,
            created_by=requested_by,
        )
        _check_lease()
    indexed = sum(c.skip_reason is None for c in collected) + len(declared)
    result = ValueIndexResult(
        build_id=build_id,
        snapshot_id=snapshot_id,
        indexed_column_count=indexed,
        skipped_column_count=len(decisions) - indexed,
        value_count=sum(len(c.values) for c in collected) + sum(map(len, declared.values())),
    )
    logger.info(
        "metadata_value_index_finished",
        extra={
            "datasource_id": datasource_id,
            "build_id": build_id,
            "snapshot_id": snapshot_id,
            "indexed_columns": result.indexed_column_count,
            "values": result.value_count,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        },
    )
    return result


@contextmanager
def protect_database_errors() -> Iterator[None]:
    """Keep raw comments and indexed values out of logs and jobs.last_error."""
    try:
        yield
    except SQLAlchemyError as exc:
        # Driver messages and bind parameters may both contain business data.
        message = f"metadata database error ({type(exc).__name__})"
        raise AppError(INTERNAL_ERROR, message, 500) from None


def _requester(payload: dict[str, Any]) -> str:
    expected = get_settings().datasource_id
    if payload.get("datasource_id") != expected:
        raise NonRetryableJobError(
            f"payload datasource_id {payload.get('datasource_id')!r} != process {expected!r}"
        )
    requester = payload.get("requested_by")
    if not isinstance(requester, str) or not requester.strip() or len(requester) > 128:
        raise NonRetryableJobError("requested_by must be a non-empty name up to 128 characters")
    return requester


def _column_keys(payload: dict[str, Any], field: str) -> list[str]:
    keys = payload.get(field, [])
    if not isinstance(keys, list) or not all(isinstance(key, str) and "." in key for key in keys):
        raise NonRetryableJobError(f"{field} must be a list of table.column names")
    return keys


@register(SYNC_KIND)
def handle_sync(payload: dict[str, Any]) -> None:
    with protect_database_errors():
        run_sync(_requester(payload))


@register(VALUE_INDEX_KIND)
def handle_value_index(payload: dict[str, Any]) -> None:
    """Payload: `datasource_id`, `requested_by`, optional `include` / `exclude` key lists."""
    with protect_database_errors():
        run_value_index(
            _requester(payload),
            include=_column_keys(payload, "include"),
            exclude=_column_keys(payload, "exclude"),
        )
