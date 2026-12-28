"""Write and load immutable snapshots (Spec 02 4.3). Callers own the transaction."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from text2sql.core.errors import METADATA_SNAPSHOT_NOT_FOUND, METADATA_SYNC_CONFLICT, AppError
from text2sql.metadata.catalog.models import (
    MetadataColumn,
    MetadataDatasource,
    MetadataForeignKey,
    MetadataIndex,
    MetadataSnapshot,
    MetadataTable,
    MetadataView,
)
from text2sql.metadata.identity import IdentityKey, assign_identities, column_key
from text2sql.metadata.snapshot import (
    ColumnInfo,
    ForeignKeyInfo,
    IndexInfo,
    SchemaSnapshot,
    ServerInfo,
    SnapshotData,
    TableData,
    TableInfo,
    ViewInfo,
    column_content_hash,
    snapshot_content_hash,
    table_content_hash,
)
from text2sql.observability.trace_context import get_trace_id

DIALECT = "mysql"


@dataclass(frozen=True)
class SaveResult:
    snapshot_id: int
    unchanged: bool


@dataclass(frozen=True)
class SnapshotSummary:
    snapshot_id: int
    server_version: str
    content_hash: str
    table_count: int
    column_count: int
    collected_at: datetime


def _upsert_datasource(session: Session, data: SnapshotData) -> None:
    """Insert on first sync and refresh the latest fields on subsequent syncs.

    The row lock serialises concurrent syncs of one data source, so two workers
    cannot both decide the schema changed and insert duplicate snapshots.
    """
    server = data.server
    latest = {
        "dialect": DIALECT,
        "database_name": data.database_name,
        "server_version": server.server_version,
        "sql_mode": server.sql_mode,
        "time_zone": server.time_zone,
        "system_time_zone": server.system_time_zone,
        "character_set": server.character_set,
        "collation_name": server.collation,
        "lower_case_table_names": server.lower_case_table_names,
    }
    stmt = insert(MetadataDatasource).values(datasource_id=data.datasource_id, **latest)
    stmt = stmt.on_conflict_do_update(
        index_elements=[MetadataDatasource.datasource_id],
        set_={**latest, "updated_at": func.now()},
    )
    session.execute(stmt)
    # PostgreSQL holds the INSERT / ON CONFLICT UPDATE lock until commit.


def latest_snapshot_id(session: Session, datasource_id: str) -> int | None:
    return session.scalar(
        select(func.max(MetadataSnapshot.id)).where(MetadataSnapshot.datasource_id == datasource_id)
    )


def save_snapshot(
    session: Session,
    data: SnapshotData,
    *,
    expected_latest: int | None | Literal["unchecked"] = "unchecked",
) -> SaveResult:
    """Deduplicate only adjacent snapshots so a recreated object gets a fresh UUID."""
    content_hash = snapshot_content_hash(data)
    _upsert_datasource(session, data)
    latest = session.execute(
        select(MetadataSnapshot.id, MetadataSnapshot.content_hash)
        .where(MetadataSnapshot.datasource_id == data.datasource_id)
        .order_by(MetadataSnapshot.id.desc())
        .limit(1)
    ).first()
    # The upsert above locks the source even for the first concurrent insert.
    # None means the collector saw an empty catalog. Only callers already
    # serializing collection or importing offline snapshots omit this check.
    current = latest.id if latest is not None else None
    if expected_latest != "unchecked" and expected_latest != current:
        raise AppError(METADATA_SYNC_CONFLICT, "采集期间快照已更新，请重新同步", 409)
    if latest is not None and latest.content_hash == content_hash:
        return SaveResult(snapshot_id=latest.id, unchanged=True)

    server = data.server
    snapshot = MetadataSnapshot(
        datasource_id=data.datasource_id,
        database_name=data.database_name,
        server_version=server.server_version,
        version_major=server.version[0],
        version_minor=server.version[1],
        version_patch=server.version[2],
        sql_mode=server.sql_mode,
        time_zone=server.time_zone,
        system_time_zone=server.system_time_zone,
        character_set=server.character_set,
        collation_name=server.collation,
        lower_case_table_names=server.lower_case_table_names,
        content_hash=content_hash,
        table_count=len(data.tables),
        column_count=sum(len(t.columns) for t in data.tables),
        collected_at=data.collected_at,
        trace_id=get_trace_id(),
    )
    session.add(snapshot)
    session.flush()

    keys: list[IdentityKey] = []
    for table in data.tables:
        keys.append(("TABLE", table.name))
        keys.extend(("COLUMN", column_key(table.name, c.name)) for c in table.columns)
    uuids = assign_identities(
        session, datasource_id=data.datasource_id, snapshot_id=snapshot.id, keys=keys
    )

    _save_tables(session, data.tables, snapshot.id, uuids)
    session.flush()
    return SaveResult(snapshot_id=snapshot.id, unchanged=False)


def _save_tables(
    session: Session,
    tables: tuple[TableData, ...],
    snapshot_id: int,
    uuids: dict[IdentityKey, UUID],
) -> None:
    # Flush the whole parent batch once to obtain generated ids. Flushing per
    # table would add thousands of round trips for a large schema.
    rows = [
        MetadataTable(
            snapshot_id=snapshot_id,
            object_uuid=uuids[("TABLE", table.name)],
            table_name=table.name,
            table_type=table.table_type,
            engine=table.engine,
            table_comment=table.comment,
            comment_flags=list(table.comment_flags),
            row_estimate=table.row_estimate,
            content_hash=table_content_hash(table),
        )
        for table in tables
    ]
    session.add_all(rows)
    session.flush()
    for table, table_row in zip(tables, rows, strict=True):
        for column in table.columns:
            session.add(
                MetadataColumn(
                    snapshot_id=snapshot_id,
                    table_id=table_row.id,
                    object_uuid=uuids[("COLUMN", column_key(table.name, column.name))],
                    column_name=column.name,
                    ordinal_position=column.ordinal_position,
                    data_type=column.data_type,
                    column_type=column.column_type,
                    is_nullable=column.is_nullable,
                    default_value=column.default_value,
                    extra=column.extra,
                    generation_expression=column.generation_expression,
                    character_set=column.character_set,
                    collation_name=column.collation,
                    column_comment=column.comment,
                    comment_flags=list(column.comment_flags),
                    is_primary=column.is_primary,
                    is_unique=column.is_unique,
                    content_hash=column_content_hash(column),
                )
            )
        for index in table.indexes:
            session.add(
                MetadataIndex(
                    snapshot_id=snapshot_id,
                    table_id=table_row.id,
                    index_name=index.name,
                    is_primary=index.is_primary,
                    is_unique=index.is_unique,
                    columns=list(index.columns),
                    sub_parts=list(index.sub_parts),
                    index_type=index.index_type,
                )
            )
        for fk in table.foreign_keys:
            session.add(
                MetadataForeignKey(
                    snapshot_id=snapshot_id,
                    table_id=table_row.id,
                    constraint_name=fk.name,
                    columns=list(fk.columns),
                    ref_table=fk.ref_table,
                    ref_columns=list(fk.ref_columns),
                    on_update=fk.on_update,
                    on_delete=fk.on_delete,
                )
            )
        if table.view is not None:
            session.add(
                MetadataView(
                    snapshot_id=snapshot_id,
                    table_id=table_row.id,
                    view_definition=table.view.definition,
                    definition_available=table.view.definition_available,
                    check_option=table.view.check_option,
                    security_type=table.view.security_type,
                )
            )


def load_snapshot(session: Session, snapshot_id: int) -> SchemaSnapshot:
    snapshot = session.get(MetadataSnapshot, snapshot_id)
    if snapshot is None:
        raise AppError(METADATA_SNAPSHOT_NOT_FOUND, f"snapshot {snapshot_id} not found", 404)

    # Use one query per collection, independent of table count. C collation
    # matches the canonical Python ordering even on locale-aware databases.
    columns: dict[int, list[MetadataColumn]] = defaultdict(list)
    for c in session.scalars(
        select(MetadataColumn)
        .where(MetadataColumn.snapshot_id == snapshot_id)
        .order_by(MetadataColumn.ordinal_position)
    ):
        columns[c.table_id].append(c)
    indexes: dict[int, list[MetadataIndex]] = defaultdict(list)
    for i in session.scalars(
        select(MetadataIndex)
        .where(MetadataIndex.snapshot_id == snapshot_id)
        .order_by(MetadataIndex.index_name.collate("C"))
    ):
        indexes[i.table_id].append(i)
    fks: dict[int, list[MetadataForeignKey]] = defaultdict(list)
    for f in session.scalars(
        select(MetadataForeignKey)
        .where(MetadataForeignKey.snapshot_id == snapshot_id)
        .order_by(MetadataForeignKey.constraint_name.collate("C"))
    ):
        fks[f.table_id].append(f)
    views = {
        v.table_id: v
        for v in session.scalars(
            select(MetadataView).where(MetadataView.snapshot_id == snapshot_id)
        )
    }

    tables = []
    for t in session.scalars(
        select(MetadataTable)
        .where(MetadataTable.snapshot_id == snapshot_id)
        .order_by(MetadataTable.table_name.collate("C"))
    ):
        view = views.get(t.id)
        tables.append(
            TableInfo(
                name=t.table_name,
                table_type="VIEW" if t.table_type == "VIEW" else "BASE TABLE",
                engine=t.engine,
                comment=t.table_comment,
                comment_flags=tuple(t.comment_flags),
                row_estimate=t.row_estimate,
                columns=tuple(
                    ColumnInfo(
                        name=c.column_name,
                        ordinal_position=c.ordinal_position,
                        data_type=c.data_type,
                        column_type=c.column_type,
                        is_nullable=c.is_nullable,
                        default_value=c.default_value,
                        extra=c.extra,
                        generation_expression=c.generation_expression,
                        character_set=c.character_set,
                        collation=c.collation_name,
                        comment=c.column_comment,
                        comment_flags=tuple(c.comment_flags),
                        is_primary=c.is_primary,
                        is_unique=c.is_unique,
                        object_uuid=c.object_uuid,
                    )
                    for c in columns.get(t.id, [])
                ),
                indexes=tuple(
                    IndexInfo(
                        name=i.index_name,
                        is_primary=i.is_primary,
                        is_unique=i.is_unique,
                        columns=tuple(i.columns),
                        sub_parts=tuple(i.sub_parts),
                        index_type=i.index_type,
                    )
                    for i in indexes.get(t.id, [])
                ),
                foreign_keys=tuple(
                    ForeignKeyInfo(
                        name=f.constraint_name,
                        columns=tuple(f.columns),
                        ref_table=f.ref_table,
                        ref_columns=tuple(f.ref_columns),
                        on_update=f.on_update,
                        on_delete=f.on_delete,
                    )
                    for f in fks.get(t.id, [])
                ),
                view=None
                if view is None
                else ViewInfo(
                    definition=view.view_definition,
                    definition_available=view.definition_available,
                    check_option=view.check_option,
                    security_type=view.security_type,
                ),
                object_uuid=t.object_uuid,
            )
        )
    return SchemaSnapshot(
        snapshot_id=snapshot.id,
        datasource_id=snapshot.datasource_id,
        database_name=snapshot.database_name,
        server=ServerInfo(
            server_version=snapshot.server_version,
            version=(snapshot.version_major, snapshot.version_minor, snapshot.version_patch),
            sql_mode=snapshot.sql_mode,
            time_zone=snapshot.time_zone,
            system_time_zone=snapshot.system_time_zone,
            character_set=snapshot.character_set,
            collation=snapshot.collation_name,
            lower_case_table_names=snapshot.lower_case_table_names,
        ),
        content_hash=snapshot.content_hash,
        collected_at=snapshot.collected_at,
        tables=tuple(tables),
    )


def list_snapshots(session: Session, datasource_id: str, limit: int = 20) -> list[SnapshotSummary]:
    rows = session.scalars(
        select(MetadataSnapshot)
        .where(MetadataSnapshot.datasource_id == datasource_id)
        .order_by(MetadataSnapshot.id.desc())
        .limit(limit)
    )
    return [
        SnapshotSummary(
            snapshot_id=s.id,
            server_version=s.server_version,
            content_hash=s.content_hash,
            table_count=s.table_count,
            column_count=s.column_count,
            collected_at=s.collected_at,
        )
        for s in rows
    ]
