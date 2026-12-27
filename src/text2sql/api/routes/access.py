"""Authenticated self-service applications and tenant-local review."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from text2sql.api.auth import get_principal, require_role
from text2sql.core.config import get_settings
from text2sql.db.system import session_scope
from text2sql.release.bundle import load_active_bundle
from text2sql.security.access import Action, apply, decide, personal_status
from text2sql.security.principals import Principal
from text2sql.security.records import PrincipalRecord, TableAccessRequest

router = APIRouter(prefix="/access", tags=["access"])
User = Annotated[Principal, Depends(get_principal)]
Admin = Annotated[Principal, Depends(require_role("admin"))]


class Justification(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=500)


class Application(Justification):
    table_name: str = Field(min_length=1, max_length=300)


class Decision(Justification):
    action: Action


class Receipt(BaseModel, from_attributes=True):
    id: int
    table_name: str
    status: str
    reason: str
    created_at: datetime
    reviewed_at: datetime | None
    review_reason: str | None
    revoked_at: datetime | None
    revoke_reason: str | None


class Review(Receipt):
    user_id: str


@router.get("/tables")
def tables(actor: User) -> dict[str, str]:
    with session_scope() as session:
        bundle = load_active_bundle(session, get_settings().datasource_id)
        return personal_status(session, actor, bundle)


@router.post("/requests", status_code=201)
def submit(body: Application, actor: User) -> Receipt:
    with session_scope() as session:
        bundle = load_active_bundle(session, get_settings().datasource_id)
        return Receipt.model_validate(apply(session, actor, bundle, body.table_name, body.reason))


@router.get("/requests")
def history(actor: User) -> list[Receipt]:
    with session_scope() as session:
        rows = session.scalars(
            select(TableAccessRequest)
            .filter_by(
                tenant_id=actor.tenant_id,
                datasource_id=get_settings().datasource_id,
                principal_id=actor.principal_id,
            )
            .order_by(TableAccessRequest.id.desc())
        )
        return [Receipt.model_validate(row) for row in rows]


@router.get("/reviews")
def reviews(actor: Admin) -> list[Review]:
    with session_scope() as session:
        rows = session.execute(
            select(TableAccessRequest, PrincipalRecord.user_id)
            .join(PrincipalRecord, PrincipalRecord.id == TableAccessRequest.principal_id)
            .where(
                TableAccessRequest.tenant_id == actor.tenant_id,
                TableAccessRequest.datasource_id == get_settings().datasource_id,
            )
            .order_by(TableAccessRequest.id.desc())
        )
        return [
            Review(**Receipt.model_validate(row).model_dump(), user_id=user) for row, user in rows
        ]


@router.post("/requests/{request_id}/decision")
def review(request_id: int, body: Decision, actor: Admin) -> Receipt:
    with session_scope() as session:
        row = decide(
            session, actor, get_settings().datasource_id, request_id, body.action, body.reason
        )
        return Receipt.model_validate(row)
