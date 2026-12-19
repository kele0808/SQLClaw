import pytest

from tests.metadata_factories import make_column, make_table
from text2sql.metadata.snapshot import ColumnData, TableData
from text2sql.metadata.structure import (
    common_columns,
    family_stem,
    summarize_structure,
    table_families,
)


def _columns(*extra: str) -> tuple[ColumnData, ...]:
    names = ("id", "status", *extra)
    return tuple(
        make_column(name, position, is_primary=name == "id")
        for position, name in enumerate(names, start=1)
    )


def _audited(name: str, *extra: str) -> TableData:
    return make_table(name, _columns("tenant_id", "created_at", "is_deleted", *extra))


@pytest.mark.parametrize(
    ("name", "stem"),
    [
        ("t_order_202401", "t_order"),
        ("t_order_2024_01", "t_order"),
        ("t_order_01", "t_order"),
        ("t_order_bak", "t_order"),
        ("T_Order_HIS", "t_order"),
        ("t_work_order", "t_work_order"),
        ("t_order_items", "t_order_items"),
    ],
)
def test_family_stem(name: str, stem: str) -> None:
    assert family_stem(name) == stem


def test_identical_shards_form_one_family_with_the_plain_table_as_representative() -> None:
    tables = (
        make_table("t_order", _columns()),
        make_table("t_order_2023", _columns()),
        make_table("t_order_bak", _columns()),
        make_table("t_customer", _columns()),
    )
    (family,) = table_families(tables)
    assert family.stem == "t_order"
    assert family.representative == "t_order"
    assert family.members == ("t_order", "t_order_2023", "t_order_bak")


def test_without_a_plain_table_the_last_shard_represents_the_family() -> None:
    tables = (make_table("t_log_202401", _columns()), make_table("t_log_202402", _columns()))
    (family,) = table_families(tables)
    assert family.representative == "t_log_202402"


def test_tables_with_different_columns_or_views_are_not_folded() -> None:
    tables = (
        make_table("t_order", _columns()),
        make_table("t_order_bak", _columns("extra")),
        make_table("t_order_2023", _columns(), table_type="VIEW"),
    )
    assert table_families(tables) == ()


def test_common_columns_need_enough_tables_and_exclude_primary_keys() -> None:
    tables = tuple(_audited(f"t_{i}") for i in range(6)) + (
        make_table("t_plain_a", _columns()),
        make_table("t_plain_b", _columns()),
    )
    # 6 of 8 base tables (75%) have the audit columns; `id` and `status` are on
    # all 8 but `id` is a primary key.
    assert common_columns(tables) == ("created_at", "is_deleted", "status", "tenant_id")


def test_common_columns_respect_the_absolute_minimum() -> None:
    tables = tuple(_audited(f"t_{i}") for i in range(4))
    assert common_columns(tables) == ()
    assert common_columns(tables, min_tables=3) == (
        "created_at",
        "is_deleted",
        "status",
        "tenant_id",
    )


def test_summary_looks_up_families() -> None:
    summary = summarize_structure(
        (make_table("t_order", _columns()), make_table("t_order_bak", _columns()))
    )
    family = summary.family_of("t_order_bak")
    assert family is not None
    assert family.representative == "t_order"
    assert summary.family_of("t_customer") is None
