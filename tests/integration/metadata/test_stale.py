import pytest
from sqlalchemy import Engine, func, select

from tests.metadata_factories import make_snapshot_data
from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.metadata.catalog.models import MetadataStaleMark
from text2sql.metadata.catalog.repository import save_snapshot
from text2sql.metadata.snapshot import ObjectType
from text2sql.metadata.stale import load_open_stale, mark_stale, resolve_stale

pytestmark = pytest.mark.integration


@pytest.fixture
def datasource(metadata_db: Engine) -> str:
    with session_scope() as session:
        save_snapshot(session, make_snapshot_data())
    return "ds_test"


def _mark(
    object_type: ObjectType = "COLUMN", key: str = "t_order.order_no", detail: str = "d1"
) -> int:
    with session_scope() as session:
        return mark_stale(
            session,
            datasource_id="ds_test",
            object_type=object_type,
            object_key=key,
            reason_code="COLUMN_REMOVED",
            detail=detail,
            source="MANUAL",
            created_by="tester",
        )


def test_repeated_mark_keeps_one_open_record(datasource: str) -> None:
    first = _mark(detail="d1")
    second = _mark(detail="d2")
    assert first == second
    with session_scope() as session:
        count = session.scalar(select(func.count()).select_from(MetadataStaleMark))
        mark = session.get(MetadataStaleMark, first)
        assert mark is not None
        assert mark.detail == "d1\nd2"
    assert count == 1


def test_resolve_then_mark_again_creates_new_record(datasource: str) -> None:
    first = _mark()
    with session_scope() as session:
        resolve_stale(session, first, resolved_by="dba", note="fixed")
    second = _mark()
    assert second != first
    with session_scope() as session:
        stale = load_open_stale(session, "ds_test")
    assert stale.keys == frozenset({("COLUMN", "t_order.order_no")})


def test_resolve_twice_fails(datasource: str) -> None:
    mark_id = _mark()
    with session_scope() as session:
        resolve_stale(session, mark_id, resolved_by="dba", note="fixed")
    with pytest.raises(AppError) as excinfo, session_scope() as session:
        resolve_stale(session, mark_id, resolved_by="dba", note="again")
    assert excinfo.value.code == "STALE_MARK_NOT_FOUND"


def test_load_open_stale_table_mark_covers_columns(datasource: str) -> None:
    _mark(object_type="TABLE", key="t_order")
    with session_scope() as session:
        stale = load_open_stale(session, "ds_test")
        other = load_open_stale(session, "other_ds")
    assert stale.column_or_table_stale("t_order.order_no")
    assert not stale.column_or_table_stale("t_customer.id")
    assert other.keys == frozenset()
