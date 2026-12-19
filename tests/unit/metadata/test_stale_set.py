from text2sql.metadata.stale import StaleSet


def test_is_stale_matches_type_and_key() -> None:
    stale = StaleSet(keys=frozenset({("COLUMN", "t.c"), ("METRIC", "order_count")}))
    assert stale.is_stale("COLUMN", "t.c")
    assert stale.is_stale("METRIC", "order_count")
    assert not stale.is_stale("TABLE", "t.c")
    assert not stale.is_stale("COLUMN", "t.d")


def test_column_or_table_stale() -> None:
    table_only = StaleSet(keys=frozenset({("TABLE", "t")}))
    assert table_only.column_or_table_stale("t.c")
    assert not table_only.column_or_table_stale("u.c")
    column_only = StaleSet(keys=frozenset({("COLUMN", "t.c")}))
    assert column_only.column_or_table_stale("t.c")
    assert not column_only.column_or_table_stale("t.d")
    assert not StaleSet(keys=frozenset()).column_or_table_stale("t.c")
