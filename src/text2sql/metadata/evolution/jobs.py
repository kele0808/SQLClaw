"""Collect outside PostgreSQL, then commit snapshot, evidence and follow-up together."""

import logging
from typing import Any

from text2sql.core.config import get_settings
from text2sql.jobs.queue import enqueue
from text2sql.jobs.worker import register
from text2sql.metadata.evolution.store import DiffResult, reconcile
from text2sql.metadata.jobs import (
    VALUE_INDEX_KIND,
    _requester,
    protect_database_errors,
    sync_transaction,
)
from text2sql.metadata.release import get_active_release_id

logger = logging.getLogger(__name__)


def run_sync_and_diff(requested_by: str) -> DiffResult:
    source = get_settings().datasource_id
    with sync_transaction(source) as (session, _, saved):
        result = DiffResult(saved.snapshot_id, saved.unchanged)
        if not saved.unchanged:
            if get_active_release_id(session, source) is not None:
                result = reconcile(session, source, requested_by)
            enqueue(
                session, VALUE_INDEX_KIND, {"datasource_id": source, "requested_by": requested_by}
            )
    logger.info(
        "metadata_diff_finished",
        extra={
            "datasource_id": source,
            "snapshot_id": result.snapshot_id,
            "changes": len(result.changes),
            "stale": len(result.impact.items),
            "affected_examples": len(result.impact.affected_examples),
        },
    )
    return result


@register("metadata.sync_and_diff")
def handle_sync_and_diff(payload: dict[str, Any]) -> None:
    with protect_database_errors():
        run_sync_and_diff(_requester(payload))
