"""Human review of flagged comments (Spec 02 M5).

A review is bound to the sha256 of the exact comment text, so editing the
comment in MySQL invalidates the old decision and hides the comment again.
"""

import hashlib
from collections.abc import Sequence
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from text2sql.metadata.catalog.models import MetadataCommentReview

Decision = Literal["ALLOW", "REDACT"]


def comment_hash(comment: str) -> str:
    return hashlib.sha256(comment.encode("utf-8")).hexdigest()


def record_review(
    session: Session,
    *,
    datasource_id: str,
    object_type: str,
    object_key: str,
    comment: str,
    decision: Decision,
    reviewer: str,
    note: str = "",
) -> None:
    """Insert a review; reviewing the same text again replaces the earlier decision."""
    values = {
        "datasource_id": datasource_id,
        "object_type": object_type,
        "object_key": object_key,
        "comment_hash": comment_hash(comment),
        "decision": decision,
        "reviewer": reviewer,
        "note": note,
    }
    stmt = insert(MetadataCommentReview).values(**values)
    stmt = stmt.on_conflict_do_update(
        index_elements=["datasource_id", "object_type", "object_key", "comment_hash"],
        set_={
            "decision": stmt.excluded.decision,
            "reviewer": stmt.excluded.reviewer,
            "note": stmt.excluded.note,
            "reviewed_at": func.now(),
        },
    )
    session.execute(stmt)


def review_decision(
    session: Session, *, datasource_id: str, object_type: str, object_key: str, comment: str
) -> Decision | None:
    """The decision recorded for exactly this comment text, or None if never reviewed."""
    decision = session.scalar(
        select(MetadataCommentReview.decision).where(
            MetadataCommentReview.datasource_id == datasource_id,
            MetadataCommentReview.object_type == object_type,
            MetadataCommentReview.object_key == object_key,
            MetadataCommentReview.comment_hash == comment_hash(comment),
        )
    )
    if decision == "ALLOW":
        return "ALLOW"
    if decision == "REDACT":
        return "REDACT"
    return None


def comment_visible(
    session: Session,
    *,
    datasource_id: str,
    object_type: str,
    object_key: str,
    comment: str,
    flags: Sequence[str],
) -> bool:
    """No flags -> visible; flagged -> visible only with an ALLOW review of this exact text."""
    if not flags:
        return True
    decision = review_decision(
        session,
        datasource_id=datasource_id,
        object_type=object_type,
        object_key=object_key,
        comment=comment,
    )
    return decision == "ALLOW"


def reviewed_comments(session: Session, datasource_id: str) -> set[tuple[str, str, str]]:
    """Batch lookup for the admin list. Both ALLOW and REDACT end pending review."""
    rows = session.execute(
        select(
            MetadataCommentReview.object_type,
            MetadataCommentReview.object_key,
            MetadataCommentReview.comment_hash,
        ).where(MetadataCommentReview.datasource_id == datasource_id)
    )
    return {(kind, key, digest) for kind, key, digest in rows}
