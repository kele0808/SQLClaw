from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import Engine, select

from tests.metadata_factories import make_column, make_snapshot_data, sample_tables
from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.metadata.catalog.models import MetadataDatasource, MetadataObjectIdentity
from text2sql.metadata.catalog.repository import (
    latest_snapshot_id,
    list_snapshots,
    load_snapshot,
    save_snapshot,
)
from text2sql.metadata.snapshot import SnapshotData, TableData, snapshot_content_hash

pytestmark = pytest.mark.integration


def _save(data: SnapshotData) -> tuple[int, bool]:
    with session_scope() as session:
        result = save_snapshot(session, data)
    return result.snapshot_id, result.unchanged


def _with_extra_column(tables: tuple[TableData, ...]) -> tuple[TableData, ...]:
    customer, order = tables
    extra = make_column("level", len(customer.columns) + 1)
    return (customer.model_copy(update={"columns": (*customer.columns, extra)}), order)


def test_save_and_load_round_trip(metadata_db: Engine) -> None:
    data = make_snapshot_data()
    snapshot_id, unchanged = _save(data)
    assert unchanged is False
    with session_scope() as session:
        loaded = load_snapshot(session, snapshot_id)
        assert latest_snapshot_id(session, "ds_test") == snapshot_id
    assert loaded.snapshot_id == snapshot_id
    assert loaded.content_hash == snapshot_content_hash(data)
    assert loaded.server == data.server
    assert [t.name for t in loaded.tables] == ["t_customer", "t_order"]
    for saved, original in zip(loaded.tables, data.tables, strict=True):
        dumped = saved.model_dump(exclude={"object_uuid", "columns"})
        assert dumped == original.model_dump(exclude={"columns"})
        assert [c.model_dump(exclude={"object_uuid"}) for c in saved.columns] == [
            c.model_dump() for c in original.columns
        ]


def test_unchanged_structure_reuses_snapshot_even_if_row_estimate_changes(
    metadata_db: Engine,
) -> None:
    first_id, _ = _save(make_snapshot_data())
    again_id, unchanged = _save(make_snapshot_data())
    assert (again_id, unchanged) == (first_id, True)
    busier = tuple(t.model_copy(update={"row_estimate": 999}) for t in sample_tables())
    busier_id, unchanged = _save(make_snapshot_data(busier))
    assert (busier_id, unchanged) == (first_id, True)


def test_new_column_creates_snapshot_and_keeps_existing_uuids(metadata_db: Engine) -> None:
    first_id, _ = _save(make_snapshot_data())
    second_id, unchanged = _save(make_snapshot_data(_with_extra_column(sample_tables())))
    assert unchanged is False
    assert second_id > first_id
    with session_scope() as session:
        first = load_snapshot(session, first_id)
        second = load_snapshot(session, second_id)
    for name in ("t_customer", "t_order"):
        old, new = first.table(name), second.table(name)
        assert old is not None and new is not None
        assert old.object_uuid == new.object_uuid
    old_id_col, new_id_col = first.column("t_customer", "id"), second.column("t_customer", "id")
    assert old_id_col is not None and new_id_col is not None
    assert old_id_col.object_uuid == new_id_col.object_uuid


def test_dropped_then_recreated_column_gets_new_uuid(metadata_db: Engine) -> None:
    _save(make_snapshot_data())
    with_level, _ = _save(make_snapshot_data(_with_extra_column(sample_tables())))
    without_level, unchanged_drop = _save(make_snapshot_data())
    recreated, unchanged_add = _save(make_snapshot_data(_with_extra_column(sample_tables())))
    # Dedup only compares with the latest snapshot, so A -> B -> A -> B makes 4 snapshots.
    assert (unchanged_drop, unchanged_add) == (False, False)
    assert len({with_level, without_level, recreated}) == 3
    with session_scope() as session:
        before = load_snapshot(session, with_level).column("t_customer", "level")
        after = load_snapshot(session, recreated).column("t_customer", "level")
        retired = session.scalars(
            select(MetadataObjectIdentity).where(
                MetadataObjectIdentity.object_key == "t_customer.level"
            )
        ).all()
    assert before is not None and after is not None
    assert before.object_uuid != after.object_uuid
    assert sorted(r.retired_at_snapshot_id is None for r in retired) == [False, True]


def test_datasource_row_tracks_latest_server_info(metadata_db: Engine) -> None:
    _save(make_snapshot_data())
    with session_scope() as session:
        row = session.get(MetadataDatasource, "ds_test")
        assert row is not None
        assert (row.dialect, row.database_name, row.server_version) == (
            "mysql",
            "t2s_meta_fixture",
            "8.0.46",
        )


def test_list_snapshots_newest_first(metadata_db: Engine) -> None:
    first_id, _ = _save(make_snapshot_data())
    second_id, _ = _save(make_snapshot_data(_with_extra_column(sample_tables())))
    with session_scope() as session:
        summaries = list_snapshots(session, "ds_test")
        limited = list_snapshots(session, "ds_test", limit=1)
        other = list_snapshots(session, "other_ds")
    assert [s.snapshot_id for s in summaries] == [second_id, first_id]
    assert summaries[0].column_count == 6
    assert [s.snapshot_id for s in limited] == [second_id]
    assert other == []


def test_load_missing_snapshot(metadata_db: Engine) -> None:
    with pytest.raises(AppError) as excinfo, session_scope() as session:
        load_snapshot(session, 424242)
    assert excinfo.value.code == "METADATA_SNAPSHOT_NOT_FOUND"


def test_concurrent_first_sync_creates_one_snapshot(metadata_db: Engine) -> None:
    barrier = Barrier(2, timeout=10)

    def sync() -> tuple[int, bool]:
        barrier.wait()
        return _save(make_snapshot_data())

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(sync) for _ in range(2)]
        first, second = (future.result(timeout=15) for future in results)
    assert first[0] == second[0]
    assert first[1] != second[1]
