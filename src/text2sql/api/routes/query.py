"""Public queries always allocate an owned conversation turn."""

from typing import Annotated

from fastapi import APIRouter, Depends

from text2sql.agent.service import QueryRequest, QueryResponse, run_query
from text2sql.api.auth import get_principal
from text2sql.conversation.service import ContinueRequest, continue_query
from text2sql.security.principals import Principal

router = APIRouter(prefix="/query", tags=["query"])
User = Annotated[Principal, Depends(get_principal)]


class QueryApiResponse(QueryResponse):
    conversation_id: str


def _public(result: QueryResponse) -> QueryApiResponse:
    # Previews have a checked plan but no executed statement.
    if not result.execution:
        result.sql = None
    return QueryApiResponse.model_validate(result.model_dump())


@router.post("")
def ask(body: QueryRequest, actor: User) -> QueryApiResponse:
    return _public(run_query(body, actor, start_conversation=True))


@router.post("/{query_id}/continue")
def followup(query_id: str, body: ContinueRequest, actor: User) -> QueryApiResponse:
    return _public(continue_query(query_id, body, actor))
