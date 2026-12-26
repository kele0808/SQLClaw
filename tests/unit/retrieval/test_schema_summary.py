from dataclasses import replace

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.metadata.stale import StaleSet
from text2sql.release.bundle import ReleaseBundle
from text2sql.retrieval.schema_summary import build_schema_summary

LIVE = StaleSet(frozenset())


def test_fold_only_live_tables(bundle: ReleaseBundle) -> None:
    snapshot = bundle.snapshot
    original = snapshot.table("t_work_process")
    assert original
    copy = original.model_copy(
        update={
            "name": "t_work_process_2024",
            "comment": "hidden",
            "comment_flags": ("instruction",),
        }
    )
    extended = replace(
        bundle, snapshot=snapshot.model_copy(update={"tables": (*snapshot.tables, copy)})
    )
    compact = build_schema_summary(extended, LIVE, level=1)
    assert "另有 1 张同构表" in compact
    assert compact.count("tenant_id") == 1
    stale = StaleSet(frozenset({("TABLE", "t_work_process")}))
    updated = build_schema_summary(extended, stale, level=1)
    assert "另有" not in updated and "t_work_process_2024" in updated
    assert "hidden" not in updated


def test_details_respect_scope_and_stale_dependencies(bundle: ReleaseBundle) -> None:
    tables = ("t_employee", "t_work_order")
    joins = build_schema_summary(bundle, LIVE, level=2, tables=tables)
    assert "WORK_ORDER_CREATOR" in joins and "phone" not in joins
    assert "t_customer" not in joins and "PK(id)" in joins
    stale = StaleSet(frozenset({("COLUMN", "t_work_order.creator_id")}))
    detailed = build_schema_summary(bundle, stale, level=3, tables=tables)
    assert "legacy_status" not in detailed
    assert "WORK_ORDER_CREATOR" not in detailed and "creator_id" not in detailed
    assert "phone varchar 敏感，禁止输出原值" in detailed
    assert not build_schema_summary(bundle, LIVE, level=3, tables=("absent",))
