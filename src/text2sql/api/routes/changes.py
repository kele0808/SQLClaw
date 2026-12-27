"""Administrator inspection of current schema evidence and unresolved dependencies."""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select

from text2sql.api.auth import require_role
from text2sql.core.config import get_settings
from text2sql.db.system import session_scope
from text2sql.metadata.catalog.models import MetadataStaleMark
from text2sql.metadata.evolution.models import MetadataChangeEvent

router = APIRouter(prefix="/metadata", dependencies=[Depends(require_role("admin"))])


class Evidence(BaseModel, from_attributes=True):
    id: int
    object_type: str
    object_key: str
    created_at: datetime


class Change(Evidence):
    from_snapshot_id: int
    to_snapshot_id: int
    kind: str
    breaking: bool
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    trace_id: str | None


class OpenMark(Evidence):
    source: str
    reason_code: str
    detail: str
    change_event_id: int | None


class Changes(BaseModel):
    changes: list[Change]
    stale: list[OpenMark]


@router.get("/changes")
def changes(from_snapshot_id: int | None = None, to_snapshot_id: int | None = None) -> Changes:
    source = get_settings().datasource_id
    events = select(MetadataChangeEvent).filter_by(datasource_id=source, superseded=False)
    if from_snapshot_id is not None:
        events = events.filter_by(from_snapshot_id=from_snapshot_id)
    if to_snapshot_id is not None:
        events = events.filter_by(to_snapshot_id=to_snapshot_id)
    # A filter on the event history must never hide a currently open manual mark.
    marks = select(MetadataStaleMark).filter_by(datasource_id=source, resolved_at=None)
    with session_scope() as session:
        return Changes(
            changes=[
                Change.model_validate(e)
                for e in session.scalars(events.order_by(MetadataChangeEvent.id.desc()))
            ],
            stale=[
                OpenMark.model_validate(m)
                for m in session.scalars(marks.order_by(MetadataStaleMark.id))
            ],
        )
