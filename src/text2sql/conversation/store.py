"""Serialize turn allocation, without holding a database lock while a query runs."""

from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from text2sql.agent.records import QueryExecution
from text2sql.conversation.models import Conversation
from text2sql.core.errors import NOT_FOUND, AppError

MAX_TURNS = 20


def attach_turn(
    session: Session, query: QueryExecution, conversation_id: str | None, parent_id: str | None
) -> QueryExecution | None:
    """Append an independent question or follow the latest terminal query.

    Only the explicit continuation endpoint may read a parent's IR. A new
    question with a conversation ID shares ordering but has no inherited plan.
    """
    owner: dict[str, Any] = {
        "principal_id": query.principal_id,
        "tenant_id": query.tenant_id,
        "datasource_id": query.datasource_id,
    }
    missing = AppError(NOT_FOUND, "找不到会话或查询", 404)
    if parent_id is not None:
        parent = session.scalar(select(QueryExecution).filter_by(query_id=parent_id, **owner))
        if not parent or not parent.conversation_id:
            raise missing
        if conversation_id is not None and conversation_id != parent.conversation_id:
            raise missing
        conversation_id = parent.conversation_id
    if conversation_id is None:
        created = Conversation(
            conversation_id="c_" + uuid4().hex, last_query_id=query.query_id, **owner
        )
        session.add(created)
        session.flush()
        query.conversation_id = created.conversation_id
        return None

    conversation = session.scalar(
        select(Conversation).filter_by(conversation_id=conversation_id, **owner).with_for_update()
    )
    if not conversation:
        raise missing
    if parent_id and conversation.last_query_id != parent_id:
        raise AppError("CONVERSATION_CONFLICT", "会话已有新问题，请从最新一轮继续", 409)
    last = session.scalar(
        select(QueryExecution)
        .filter_by(query_id=conversation.last_query_id, conversation_id=conversation_id, **owner)
        .execution_options(populate_existing=True)
    )
    if last is None:
        raise missing
    if last.status == "running":
        raise AppError("CONVERSATION_BUSY", "上一轮仍在处理中", 409)
    if last.turn_index + 1 >= MAX_TURNS:
        raise AppError("CONVERSATION_TOO_LONG", "会话已达 20 轮，请新建会话", 409)
    query.conversation_id = conversation_id
    query.turn_index = last.turn_index + 1
    query.parent_query_id = parent_id
    conversation.last_query_id = query.query_id
    return last if parent_id else None
