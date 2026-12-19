"""Distinct values of the value-index columns (Spec 02 M10).

This is the only part of Spec 02 that reads business rows. It runs on the same
read-only `t2s_ro` engine as the structure collector, one bounded query per
column:

* `MAX_EXECUTION_TIME` hint (MySQL 5.7.8+) stops a slow scan on the server;
  the column is then recorded as `TIMEOUT` instead of failing the build.
* `LIMIT max_distinct + 1` tells "too many values" apart without counting.
* the tenant column is selected next to the value, so search can filter by
  tenant and the index never leaks values across tenants.
* big tables (`path == "big_table"`) are read only when EXPLAIN shows a loose
  index scan, whose cost depends on the number of distinct values, not rows.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError

from text2sql.metadata.value_index import ColumnDecision

# MySQL ER_QUERY_TIMEOUT (MAX_EXECUTION_TIME exceeded); MariaDB ER_STATEMENT_TIMEOUT.
TIMEOUT_ERROR_CODES = frozenset({3024, 1969})
LOOSE_SCAN_MARKER = "Using index for group-by"
ROW_ESTIMATES_SQL = (
    "SELECT TABLE_NAME, TABLE_ROWS FROM information_schema.TABLES "
    "WHERE TABLE_SCHEMA = :db AND TABLE_TYPE = 'BASE TABLE'"
)
# 8.0 caches TABLE_ROWS for information_schema_stats_expiry (default 86400 s);
# 0 makes this session read the storage engine. Session-only, needs no privilege.
STATS_EXPIRY_SQL = "SET SESSION information_schema_stats_expiry = 0"

CollectSkipReason = Literal["TOO_MANY_VALUES", "TIMEOUT", "NO_LOOSE_SCAN"]


@dataclass(frozen=True)
class CollectedColumn:
    table: str
    column: str
    values: tuple[tuple[str | None, str], ...]  # (tenant_key, value), empty when skipped
    skip_reason: CollectSkipReason | None

    @property
    def key(self) -> str:
        return f"{self.table}.{self.column}"


def quote_identifier(name: str) -> str:
    # SQLAlchemy text() scans for :bind even inside quoted MySQL identifiers.
    escaped = name.replace("`", "``").replace(":", r"\:")
    return f"`{escaped}`"


def distinct_values_sql(
    table: str, column: str, *, tenant_column: str | None, timeout_ms: int
) -> str:
    col = quote_identifier(column)
    # Bare columns only: CAST(...) or a constant in the DISTINCT list stops MySQL
    # from using a loose index scan (Spec 02 4.11, measured on 5.7 and 8.0).
    selected = f"{col} AS value"
    if tenant_column:
        selected = f"{quote_identifier(tenant_column)} AS tenant_key, {selected}"
    # Identifiers come from the snapshot and are backtick-quoted; values are bound.
    return (
        f"SELECT /*+ MAX_EXECUTION_TIME({int(timeout_ms)}) */ DISTINCT {selected} "  # noqa: S608
        f"FROM {quote_identifier(table)} "
        f"WHERE {col} IS NOT NULL AND {col} <> '' AND CHAR_LENGTH({col}) <= :max_length "
        "LIMIT :limit"
    )


def live_row_estimates(
    engine: Engine, database: str, *, server_version: tuple[int, int, int]
) -> dict[str, int | None]:
    """TABLE_ROWS of every base table now; the snapshot's values may be old."""
    with engine.connect() as conn:
        if server_version >= (8, 0, 0):
            conn.execute(text(STATS_EXPIRY_SQL))
        rows = conn.execute(text(ROW_ESTIMATES_SQL), {"db": database}).all()
    return {_text(name): None if count is None else int(count) for name, count in rows}


def explain_sql(sql: str) -> str:
    # TRADITIONAL keeps the `Extra` column even if 8.0.32+ `explain_format` is changed.
    return f"EXPLAIN FORMAT=TRADITIONAL {sql}"


def uses_loose_scan(plan_rows: Iterable[Mapping[Any, Any]]) -> bool:
    return any(LOOSE_SCAN_MARKER in (row.get("Extra") or "") for row in plan_rows)


def mysql_error_code(exc: OperationalError) -> int | None:
    args = getattr(exc.orig, "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def _text(value: Any) -> str:
    return value.decode("utf-8") if isinstance(value, bytes) else str(value)


def _pair(row: Sequence[Any], *, has_tenant: bool) -> tuple[str | None, str]:
    if not has_tenant:
        return None, _text(row[0])
    return _text(row[0]), _text(row[1])


def collect_values(
    engine: Engine,
    decisions: Sequence[ColumnDecision],
    *,
    max_distinct: int,
    max_length: int,
    timeout_ms: int,
    before_column: Callable[[], None] | None = None,
) -> list[CollectedColumn]:
    """Read the eligible columns; skipped decisions are not queried."""
    collected: list[CollectedColumn] = []
    with engine.connect() as conn:
        for decision in decisions:
            if not decision.eligible:
                continue
            if before_column is not None:
                before_column()
            sql = distinct_values_sql(
                decision.table,
                decision.column,
                tenant_column=decision.tenant_column,
                timeout_ms=timeout_ms,
            )
            params = {"max_length": max_length, "limit": max_distinct + 1}
            try:
                if decision.path == "big_table":
                    plan = conn.execute(text(explain_sql(sql)), params).mappings().all()
                    if not uses_loose_scan(plan):
                        collected.append(
                            CollectedColumn(decision.table, decision.column, (), "NO_LOOSE_SCAN")
                        )
                        continue
                rows = conn.execute(text(sql), params).all()
            except OperationalError as exc:
                if mysql_error_code(exc) not in TIMEOUT_ERROR_CODES:
                    raise
                collected.append(CollectedColumn(decision.table, decision.column, (), "TIMEOUT"))
                continue
            if len(rows) > max_distinct:
                collected.append(
                    CollectedColumn(decision.table, decision.column, (), "TOO_MANY_VALUES")
                )
                continue
            has_tenant = decision.tenant_column is not None
            # NULL is reserved for explicitly single-tenant tables. A row
            # missing its tenant must never enter that searchable namespace.
            values = tuple(
                _pair(row, has_tenant=has_tenant)
                for row in rows
                if not has_tenant or row[0] is not None
            )
            collected.append(CollectedColumn(decision.table, decision.column, values, None))
    return collected
