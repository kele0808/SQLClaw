"""STALE marks (Spec 02 M7): written by Specs 08/09, read by Specs 06/08.

Not cached: a mark must take effect on the very next query.
"""

from dataclasses import dataclass
from typing import Literal, cast

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from text2sql.core.errors import STALE_MARK_NOT_FOUND, AppError
from text2sql.metadata.catalog.models import MetadataDatasource, MetadataStaleMark
from text2sql.metadata.snapshot import ObjectType

StaleSource = Literal["SCHEMA_DIFF", "EXECUTION_DRIFT", "MANUAL"]


@dataclass(frozen=True)
class StaleSet:
    keys: frozenset[tuple[ObjectType, str]]

    def is_stale(self, object_type: ObjectType, object_key: str) -> bool:
        return (object_type, object_key) in self.keys

    def column_or_table_stale(self, column_key: str) -> bool:
        """`"t.c"` is stale if column `t.c` or table `t` is marked."""
        table = column_key.split(".", 1)[0]
        return self.is_stale("COLUMN", column_key) or self.is_stale("TABLE", table)


def mark_stale(
    session: Session,
    *,
    datasource_id: str,
    object_type: ObjectType,
    object_key: str,
    reason_code: str,
    detail: str,
    source: StaleSource,
    created_by: str,
    change_event_id: int | None = None,
) -> int:
    """Open a mark, or append `detail` to the open mark of the same object; return its id."""
    # Serialize with publication even if the object has no open mark yet.
    session.get(MetadataDatasource, datasource_id, with_for_update=True)
    stmt = insert(MetadataStaleMark).values(
        datasource_id=datasource_id,
        object_type=object_type,
        object_key=object_key,
        reason_code=reason_code,
        detail=detail,
        source=source,
        change_event_id=change_event_id,
        created_by=created_by,
    )
    upsert = stmt.on_conflict_do_update(
        index_elements=["datasource_id", "object_type", "object_key"],
        index_where=MetadataStaleMark.resolved_at.is_(None),
        set_={
            "detail": MetadataStaleMark.detail + "\n" + stmt.excluded.detail,
            "last_seen_at": func.clock_timestamp(),
            # An operator hold must survive subsequent automatic observations.
            **({"source": "MANUAL", "reason_code": reason_code} if source == "MANUAL" else {}),
        },
    ).returning(MetadataStaleMark.id)
    return int(session.execute(upsert).scalar_one())


def resolve_stale(session: Session, mark_id: int, *, resolved_by: str, note: str) -> None:
    result = session.execute(
        update(MetadataStaleMark)
        .where(MetadataStaleMark.id == mark_id, MetadataStaleMark.resolved_at.is_(None))
        .values(resolved_at=func.now(), resolved_by=resolved_by, resolution_note=note)
        .returning(MetadataStaleMark.id)
    )
    if result.scalar_one_or_none() is None:
        raise AppError(STALE_MARK_NOT_FOUND, f"open stale mark {mark_id} not found", 404)


def load_open_stale(session: Session, datasource_id: str) -> StaleSet:
    rows = session.execute(
        select(MetadataStaleMark.object_type, MetadataStaleMark.object_key).where(
            MetadataStaleMark.datasource_id == datasource_id,
            MetadataStaleMark.resolved_at.is_(None),
        )
    )
    # The CHECK constraint guarantees object_type is one of ObjectType's values.
    return StaleSet(keys=frozenset((cast(ObjectType, t), k) for t, k in rows))
