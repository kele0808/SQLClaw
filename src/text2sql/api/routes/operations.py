"""Expose the configured source and its background work without exposing credentials."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from text2sql.api.auth import get_principal, require_role
from text2sql.core.config import get_settings
from text2sql.core.errors import NOT_FOUND, AppError
from text2sql.db.models import Job
from text2sql.db.system import session_scope
from text2sql.jobs.queue import enqueue
from text2sql.metadata.catalog.models import MetadataDatasource, MetadataRelease
from text2sql.metadata.release import get_active_release_id
from text2sql.observability.metrics import Metrics, read_metrics
from text2sql.security.principals import Principal

router = APIRouter(tags=["operations"])
Admin = Annotated[Principal, Depends(require_role("admin"))]


class Datasource(BaseModel):
    datasource_id: str
    dialect: str
    db_version: str | None
    active_release_id: int | None


class SyncRequest(BaseModel, extra="forbid"):
    """All worker arguments are derived from the authenticated request."""


class JobStatus(BaseModel):
    kind: str
    status: str
    attempts: int
    last_error: str | None
    trace_id: str | None


@router.get("/datasources", dependencies=[Depends(get_principal)])
def sources() -> list[Datasource]:
    source = get_settings().datasource_id
    with session_scope() as session:
        row = session.get(MetadataDatasource, source)
        return [
            Datasource(
                datasource_id=source,
                dialect="mysql",
                db_version=row.server_version if row else None,
                active_release_id=get_active_release_id(session, source),
            )
        ]


@router.post("/metadata/sync", status_code=202)
def synchronize(actor: Admin, body: SyncRequest | None = None) -> dict[str, int]:
    with session_scope() as session:
        job = enqueue(
            session,
            "metadata.sync_and_diff",
            {"datasource_id": get_settings().datasource_id, "requested_by": actor.user_id},
        )
        return {"job_id": job}


def _job_source(session: Session, job: Job) -> str | None:
    # Evaluation payloads intentionally contain no caller-supplied source.
    # The immutable release is the authority even after a pointer change.
    if job.kind == "evaluation.run":
        rid = job.payload.get("release_id")
        if type(rid) is not int or not 0 < rid < 2**63:
            return None
        release = session.get(MetadataRelease, rid)
        return release.datasource_id if release else None
    return job.payload.get("datasource_id")


@router.get("/jobs/{job_id}", dependencies=[Depends(require_role("admin"))])
def status(job_id: Annotated[int, Path(gt=0, lt=2**63)]) -> JobStatus:
    with session_scope() as session:
        job = session.get(Job, job_id)
        if job is None or _job_source(session, job) != get_settings().datasource_id:
            raise AppError(NOT_FOUND, "任务不存在", 404)
        # Worker exceptions can include SQL parameters. Correlate by trace
        # instead of returning arbitrary driver text in the HTTP response.
        return JobStatus(
            kind=job.kind,
            status=job.status,
            attempts=job.attempts,
            last_error="任务执行出错，请按追踪编号排查" if job.last_error else None,
            trace_id=job.trace_id,
        )


@router.get("/metrics")
def metrics(actor: Admin, days: Annotated[int, Query(ge=1, le=3650)] = 7) -> Metrics:
    with session_scope() as session:
        return read_metrics(
            session, source=get_settings().datasource_id, tenant=actor.tenant_id, days=days
        )
