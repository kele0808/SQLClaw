"""Project metadata to the fields allowed by Spec 08 §4.3."""

from sqlalchemy.orm import Session

from text2sql.metadata.comment_review import comment_visible
from text2sql.metadata.snapshot import ColumnData, TableData
from text2sql.semantic.models import ColumnAnnotation


def describe_column(
    session: Session | None,
    datasource_id: str,
    table: str,
    column: ColumnData,
    annotation: ColumnAnnotation,
) -> str:
    # column_type can embed ENUM labels. Use the base data type even when
    # an administrator has reviewed the comment for a sensitive column.
    label = f"{column.name} {column.data_type}"
    if annotation.sensitivity != "NONE":
        return f"{label} 敏感，禁止输出原值"
    if column.is_nullable:
        label += " 可空"
    comment = visible_comment(session, datasource_id, f"{table}.{column.name}", column)
    return f"{label} {comment}" if comment else label


def visible_comment(
    session: Session | None, datasource_id: str, key: str, obj: ColumnData | TableData
) -> str:
    """Without a review session, flagged text is always withheld."""
    if not obj.comment_flags:
        return obj.comment
    if session is not None and comment_visible(
        session,
        datasource_id=datasource_id,
        object_type="COLUMN" if isinstance(obj, ColumnData) else "TABLE",
        object_key=key,
        comment=obj.comment,
        flags=obj.comment_flags,
    ):
        return obj.comment
    return ""
