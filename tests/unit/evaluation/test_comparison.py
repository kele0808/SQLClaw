from datetime import date, datetime
from decimal import Decimal
from typing import Any

import pytest

from text2sql.evaluation.comparison import CompareOptions, ResultSet, compare_results
from text2sql.evaluation.dataset import Oracle
from text2sql.evaluation.oracles import check_oracles


def rows(*values: tuple[Any, ...]) -> ResultSet:
    return ResultSet(tuple("abcd"[: len(values[0])]), values)


@pytest.mark.parametrize(
    ("a", "b", "equal"),
    [
        (1, True, False),
        (None, None, True),
        (None, 0, False),
        (b"abc", "abc", True),
        (date(2026, 1, 1), "2026-01-01", True),
        (datetime(2026, 1, 1), "2026-01-01T00:00:00", True),
        (2**60, 2**60 + 1, False),
        (1, Decimal("1.0"), True),
        (1, Decimal("1.01"), False),
        (Decimal("0.3333"), Decimal("0.33333333"), True),
        (Decimal("0.1"), 0.10001, True),
        (0, 0.0001, True),
        (0, 0.00011, False),
    ],
)
def test_scalars(a: object, b: object, equal: bool) -> None:
    assert compare_results(rows((a,)), rows((b,))).match is equal


def test_multisets_alignment_and_inflation() -> None:
    gold = rows(("a", 2), ("b", 3), ("a", 2))
    pred = rows((3, None, "b"), (2, None, "a"), (2, None, "a"))
    assert compare_results(gold, pred).column_mapping == (2, 0)
    assert compare_results(gold, pred, CompareOptions(order_sensitive=True)).reason == "ORDER"
    assert (
        compare_results(gold, pred, CompareOptions(max_extra_columns=0)).reason
        == "TOO_MANY_EXTRA_COLUMNS"
    )
    assert compare_results(gold, rows(("a", 2))).reason == "ROW_COUNT"
    assert not compare_results(gold, rows(("b", 3), ("a", 2), ("b", 3))).match
    assert compare_results(gold, rows(("b", 3), ("a", 2), ("a", 6))).inflated
    assert not compare_results(gold, rows(("b", 2), ("a", 3), ("a", 6))).inflated
    assert compare_results(rows(("a", 1), ("b", 2)), rows(("a", 2), ("b", 1))).reason == "VALUES"


@pytest.mark.parametrize(
    "oracle",
    [
        Oracle(kind="NON_NEGATIVE", column="a"),
        Oracle(kind="RANGE", column="a", min=0, max=2),
        Oracle(kind="UNIQUE_KEYS", columns=("a",)),
        Oracle(kind="LTE_COLUMN", column="b", other="a"),
    ],
)
def test_oracles_use_mapped_columns(oracle: Oracle) -> None:
    gold = rows((1, 0), (2, 1))
    assert not check_oracles([oracle], gold, rows((0, 1), (1, 2)), (1, 0))
    assert check_oracles([oracle], gold, rows((0, -1), (0, -1)), (1, 0))[0]["kind"] == oracle.kind
    assert check_oracles([oracle], gold, gold, None)[0]["kind"] == "ORACLE_UNRESOLVED"


def test_many_identical_columns_still_find_an_injective_projection() -> None:
    gold = ResultSet(tuple("abcdefg"), ((1,) * 7,))
    pred = ResultSet(tuple("abcdefgh"), ((1,) * 7 + (2,),))
    assert compare_results(gold, pred).match
