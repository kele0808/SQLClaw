from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from text2sql.metadata.collector.values import (
    ROW_ESTIMATES_SQL,
    STATS_EXPIRY_SQL,
    collect_values,
    distinct_values_sql,
    explain_sql,
    live_row_estimates,
    mysql_error_code,
    quote_identifier,
    uses_loose_scan,
)
from text2sql.metadata.value_index import ColumnDecision


def test_quote_identifier_escapes_backticks() -> None:
    assert quote_identifier("t_order") == "`t_order`"
    assert quote_identifier("we`ird") == "`we``ird`"


def test_distinct_values_sql_with_and_without_tenant() -> None:
    sql = distinct_values_sql("t_customer", "region", tenant_column="tenant_id", timeout_ms=3000)
    assert sql == (
        "SELECT /*+ MAX_EXECUTION_TIME(3000) */ DISTINCT `tenant_id` AS tenant_key, "
        "`region` AS value FROM `t_customer` WHERE `region` IS NOT NULL AND `region` <> '' "
        "AND CHAR_LENGTH(`region`) <= :max_length LIMIT :limit"
    )
    # Bare columns only: CAST(...) or a constant would disable the loose index scan.
    assert distinct_values_sql("t_tag", "tag", tenant_column=None, timeout_ms=10) == (
        "SELECT /*+ MAX_EXECUTION_TIME(10) */ DISTINCT `tag` AS value FROM `t_tag` "
        "WHERE `tag` IS NOT NULL AND `tag` <> '' AND CHAR_LENGTH(`tag`) <= :max_length "
        "LIMIT :limit"
    )


def test_uses_loose_scan() -> None:
    assert explain_sql("SELECT 1") == "EXPLAIN FORMAT=TRADITIONAL SELECT 1"
    assert uses_loose_scan([{"Extra": "Using where; Using index for group-by; Using temporary"}])
    assert not uses_loose_scan([{"Extra": "Using where; Using index; Using temporary"}])
    assert not uses_loose_scan([{"Extra": None}])
    assert not uses_loose_scan([])


class _Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return self._rows

    def mappings(self) -> "_Result":
        return self


class _Conn:
    """Answers by column name; EXPLAIN statements read `explains`, others `answers`."""

    def __init__(
        self,
        answers: Mapping[str, list[Any] | Exception],
        explains: Mapping[str, list[dict[str, Any]]] | None = None,
    ) -> None:
        self.answers = answers
        self.explains = explains or {}
        self.statements: list[str] = []
        self.params: list[Mapping[str, Any]] = []

    def execute(self, statement: Any, params: Mapping[str, Any]) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        self.params.append(params)
        source: Mapping[str, Any] = self.explains if sql.startswith("EXPLAIN") else self.answers
        for column, answer in source.items():
            if f"`{column}` AS value" in sql:
                if isinstance(answer, Exception):
                    raise answer
                return _Result(answer)
        raise AssertionError(sql)


class _Engine:
    def __init__(self, conn: Any) -> None:
        self.conn = conn

    @contextmanager
    def connect(self) -> Iterator[Any]:
        yield self.conn


def _decision(column: str, reason: Any = None) -> ColumnDecision:
    return ColumnDecision("t_customer", column, "tenant_id", reason)


def _timeout(code: int) -> OperationalError:
    return OperationalError("SELECT", {}, Exception(code, "timeout"))


def test_collect_values_classifies_columns() -> None:
    conn = _Conn(
        {
            "region": [(1001, "华东区"), ("1002", b"\xe5\x8d\x8e\xe5\x8d\x97")],
            "level": [(None, "A"), (None, "B"), (None, "C")],
            "slow": _timeout(3024),
            "tag": [("vip",)],
        }
    )
    decisions = [
        _decision("region"),
        _decision("level"),
        _decision("slow"),
        _decision("skipped", "NAME_PATTERN"),
        ColumnDecision("t_tag", "tag", None, None),
    ]
    collected = collect_values(
        cast(Engine, _Engine(conn)), decisions, max_distinct=2, max_length=64, timeout_ms=100
    )
    assert [(c.key, c.skip_reason, c.values) for c in collected] == [
        ("t_customer.region", None, (("1001", "华东区"), ("1002", "华南"))),
        ("t_customer.level", "TOO_MANY_VALUES", ()),
        ("t_customer.slow", "TIMEOUT", ()),
        ("t_tag.tag", None, ((None, "vip"),)),
    ]
    assert conn.params[0] == {"max_length": 64, "limit": 3}
    assert not any(sql.startswith("EXPLAIN") for sql in conn.statements)  # normal path


def test_big_table_columns_are_read_only_through_a_loose_index_scan() -> None:
    conn = _Conn(
        {"status": [(1001, "PAID"), (1002, "NEW")]},
        explains={
            "status": [{"id": 1, "Extra": "Using where; Using index for group-by"}],
            "note": [{"id": 1, "Extra": "Using where; Using index; Using temporary"}],
        },
    )
    decisions = [
        ColumnDecision("t_order", "status", "tenant_id", None, "big_table"),
        ColumnDecision("t_order", "note", "tenant_id", None, "big_table"),
    ]
    collected = collect_values(
        cast(Engine, _Engine(conn)), decisions, max_distinct=10, max_length=64, timeout_ms=100
    )
    assert [(c.key, c.skip_reason, c.values) for c in collected] == [
        ("t_order.status", None, (("1001", "PAID"), ("1002", "NEW"))),
        ("t_order.note", "NO_LOOSE_SCAN", ()),
    ]
    # `note` is never queried: EXPLAIN alone decided to skip it.
    assert [sql.split(" ", 1)[0] for sql in conn.statements] == ["EXPLAIN", "SELECT", "EXPLAIN"]
    assert conn.params[0] == conn.params[1] == {"max_length": 64, "limit": 11}


def test_other_operational_errors_propagate() -> None:
    conn = _Conn({"region": _timeout(1045)})
    with pytest.raises(OperationalError):
        collect_values(
            cast(Engine, _Engine(conn)),
            [_decision("region")],
            max_distinct=10,
            max_length=64,
            timeout_ms=100,
        )


def test_mysql_error_code() -> None:
    assert mysql_error_code(_timeout(1969)) == 1969
    assert mysql_error_code(OperationalError("x", {}, Exception("no code"))) is None


class _RecordingConn:
    def __init__(self, rows: list[Any]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, Mapping[str, Any] | None]] = []

    def execute(self, statement: Any, params: Mapping[str, Any] | None = None) -> _Result:
        self.calls.append((str(statement), params))
        return _Result(self.rows if params else [])


@pytest.mark.parametrize(("version", "sets_expiry"), [((8, 0, 46), True), ((5, 7, 44), False)])
def test_live_row_estimates(version: tuple[int, int, int], sets_expiry: bool) -> None:
    conn = _RecordingConn([("t_order", 2_500_000), ("t_new", None)])
    estimates = live_row_estimates(
        cast(Engine, _Engine(conn)), "t2s_business", server_version=version
    )
    assert estimates == {"t_order": 2_500_000, "t_new": None}
    expected: list[tuple[str, Mapping[str, Any] | None]] = [
        (ROW_ESTIMATES_SQL, {"db": "t2s_business"})
    ]
    if sets_expiry:
        expected.insert(0, (STATS_EXPIRY_SQL, None))
    assert conn.calls == expected
