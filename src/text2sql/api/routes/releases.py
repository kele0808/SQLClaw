"""Administrative release actions scoped to the server's configured source."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.orm import Session

from text2sql.api.auth import require_role
from text2sql.core.config import get_settings
from text2sql.core.errors import RELEASE_INVALID, RELEASE_NOT_FOUND, AppError
from text2sql.db.system import session_scope
from text2sql.evaluation.jobs import PredictorName, RunPayload
from text2sql.evaluation.models import EvalRun
from text2sql.jobs.queue import enqueue
from text2sql.metadata.catalog.models import MetadataRelease
from text2sql.metadata.catalog.repository import load_snapshot
from text2sql.metadata.jobs import protect_database_errors
from text2sql.metadata.publisher import (
    PublishReport,
    RollbackReport,
    publish_release,
    rollback_release,
)
from text2sql.metadata.release import get_active_release_id
from text2sql.release.builder import build_candidate_release
from text2sql.security.principals import Principal

router = APIRouter(tags=["releases"])
Admin = Annotated[Principal, Depends(require_role("admin"))]
ReleaseId = Annotated[int, Path(gt=0, lt=2**63)]


class Build(BaseModel, extra="forbid"):
    note: str = Field(default="", max_length=1000)


class Action(BaseModel, extra="forbid", str_strip_whitespace=True):
    reason: str = Field(min_length=1, max_length=1000)


class Publish(Action):
    regression_note: str | None = Field(default=None, max_length=2000)


class Rollback(Action):
    force: StrictBool = False


class Evaluate(BaseModel, extra="forbid"):
    predictor: PredictorName
    release_id: int = Field(strict=True, gt=0, lt=2**63)


class ReleaseView(BaseModel, from_attributes=True):
    release_id: int = Field(validation_alias="id")
    snapshot_id: int
    join_graph_version_id: int | None
    semantic_version_id: int | None
    prompt_version: str | None
    model_version: str | None
    status: str
    evaluation_status: str
    eval_run_id: int | None
    latest_agent_verdict: str | None = None
    active: bool = False


def _local(session: Session, rid: int) -> MetadataRelease:
    row = session.get(MetadataRelease, rid)
    if not row or row.datasource_id != get_settings().datasource_id:
        raise AppError(RELEASE_NOT_FOUND, "版本不存在", 404)
    return row


@router.get("/metadata/releases")
def releases(actor: Admin) -> list[ReleaseView]:
    source = get_settings().datasource_id
    # A later experiment must not overwrite the run bound at publication.
    latest = (
        select(EvalRun.verdict)
        .where(
            EvalRun.release_id == MetadataRelease.id,
            EvalRun.predictor == "agent",
            EvalRun.datasource_id == source,
        )
        .order_by(EvalRun.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    with session_scope() as session:
        active = get_active_release_id(session, source)
        rows = session.execute(
            select(MetadataRelease, latest)
            .where(MetadataRelease.datasource_id == source)
            .order_by(MetadataRelease.id.desc())
        )
        return [
            ReleaseView.model_validate(row).model_copy(
                update={"active": row.id == active, "latest_agent_verdict": verdict}
            )
            for row, verdict in rows
        ]


@router.post("/metadata/releases", status_code=201)
def build(actor: Admin, body: Build | None = None) -> dict[str, int]:
    settings = get_settings()
    with protect_database_errors(), session_scope() as session:
        try:
            rid = build_candidate_release(
                session,
                datasource_id=settings.datasource_id,
                semantic_dir=settings.semantic_dir,
                created_by=actor.user_id,
                note=body.note if body else "",
            )
        except (ValueError, OSError) as exc:
            raise AppError(RELEASE_INVALID, "请检查快照和语义定义", 409) from exc
        return {"release_id": rid}


@router.post("/metadata/releases/{release_id}/publish")
def publish(release_id: ReleaseId, actor: Admin, body: Publish) -> PublishReport:
    with protect_database_errors(), session_scope() as session:
        row = _local(session, release_id)
        return publish_release(
            session,
            row.id,
            actor=actor.user_id,
            reason=body.reason,
            regression_note=body.regression_note,
        )


@router.post("/metadata/releases/{release_id}/rollback")
def rollback(release_id: ReleaseId, actor: Admin, body: Rollback) -> RollbackReport:
    with protect_database_errors(), session_scope() as session:
        row = _local(session, release_id)
        return rollback_release(
            session,
            datasource_id=row.datasource_id,
            to_release_id=row.id,
            actor=actor.user_id,
            reason=body.reason,
            force=body.force,
        )


@router.post("/evaluation/run", status_code=202)
def evaluate(actor: Admin, body: Evaluate) -> dict[str, int]:
    with session_scope() as session:
        row = _local(session, body.release_id)
        target = load_snapshot(session, row.snapshot_id).target_key()
        payload = RunPayload(
            predictor=body.predictor, target=target, release_id=row.id, requested_by=actor.user_id
        )
        return {"job_id": enqueue(session, "evaluation.run", payload.model_dump())}
