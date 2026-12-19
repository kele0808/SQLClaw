"""Value index rules (Spec 02 M10): which columns to index and how values are matched.

Pure functions only. The collector (`collector/values.py`) reads the values,
`catalog/value_store.py` stores and searches them. The column rules follow the
CHESS preprocessing idea (skip ids, urls, emails, phones, addresses; keep
short text columns) plus two rules of our own: sensitive-looking comments are
skipped, and in multi-tenant databases every value keeps its tenant key.

Tables over `max_rows` are not skipped whole: a column there is read only
when a BTREE index starts with (tenant column, column), so MySQL can answer
the DISTINCT with a loose index scan whose cost depends on the number of
distinct values, not rows. The collector confirms that plan with EXPLAIN.
"""

import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from text2sql.metadata.snapshot import ColumnData, TableData

SkipReason = Literal[
    "VIEW",
    "TABLE_GONE",
    "NO_TENANT_KEY",
    "TYPE_TOO_LONG",
    "KEY_COLUMN",
    "NAME_PATTERN",
    "SENSITIVE_HINT",
    "BIG_TABLE_NO_INDEX",
    "EXCLUDED",
    "TOO_MANY_VALUES",
    "TIMEOUT",
    "NO_LOOSE_SCAN",
]
ScanPath = Literal["normal", "big_table"]

SHORT_TEXT_TYPES = frozenset({"char", "varchar", "enum"})
LONG_TEXT_TYPES = frozenset({"tinytext", "text", "mediumtext", "longtext"})
TEXT_TYPES = SHORT_TEXT_TYPES | LONG_TEXT_TYPES
MAX_DECLARED_LENGTH = 255

_LENGTH = re.compile(r"\((\d+)\)")
_NAME_SKIP = re.compile(
    r"(?:(?:^|_)(?:id|ids|uuid|guid|no|num|code|key)|token|secret|password|passwd|pwd|hash|salt|"
    r"sign|url|uri|link|path|email|mail|phone|mobile|tel|fax|address|addr|ip|mac|"
    r"idcard|card|bank|account)$"
)
_SENSITIVE_HINTS = ("手机", "电话", "邮箱", "地址", "身份证", "证件", "姓名", "密码", "银行卡")
_WORD = re.compile(r"\w+")


@dataclass(frozen=True)
class ColumnDecision:
    table: str
    column: str
    tenant_column: str | None  # actual tenant column name in this table, if any
    skip_reason: SkipReason | None
    # "big_table": the table is over max_rows, so the collector must see a loose
    # index scan in EXPLAIN before it reads the column (Spec 02 4.11).
    path: ScanPath = "normal"

    @property
    def key(self) -> str:
        return f"{self.table}.{self.column}"

    @property
    def eligible(self) -> bool:
        return self.skip_reason is None


def has_loose_scan_index(table: TableData, column: str, tenant_column: str | None) -> bool:
    """A BTREE index leads with (tenant_column, column), or column alone without a tenant.

    Prefix parts (`sub_parts` not None) do not count: MySQL cannot loose-scan
    an index that stores only the first N characters of a value.
    """
    leading = [tenant_column.lower()] if tenant_column else []
    leading.append(column.lower())
    width = len(leading)
    for index in table.indexes:
        if index.index_type.upper() != "BTREE" or len(index.columns) < width:
            continue
        names = [name.lower() for name in index.columns[:width]]
        if names == leading and all(part is None for part in index.sub_parts[:width]):
            return True
    return False


def _declared_length(column: ColumnData) -> int | None:
    match = _LENGTH.search(column.column_type)
    return int(match.group(1)) if match else None


def _column_reason(
    column: ColumnData, key_columns: set[str], *, included: bool
) -> SkipReason | None:
    name = column.name.lower()
    if column.is_primary or column.is_unique or name in key_columns:
        return "KEY_COLUMN"
    if included:
        return None
    if column.data_type in LONG_TEXT_TYPES:
        return "TYPE_TOO_LONG"
    length = _declared_length(column)
    if column.data_type != "enum" and length is not None and length > MAX_DECLARED_LENGTH:
        return "TYPE_TOO_LONG"
    if _NAME_SKIP.search(name):
        return "NAME_PATTERN"
    if any(hint in column.comment for hint in _SENSITIVE_HINTS):
        return "SENSITIVE_HINT"
    return None


def plan_value_columns(
    tables: Sequence[TableData],
    *,
    tenant_column: str | None,
    max_rows: int,
    include: Collection[str] = (),
    exclude: Collection[str] = (),
    row_estimates: Mapping[str, int | None] | None = None,
) -> list[ColumnDecision]:
    """One decision per text column (char/varchar/enum/text types), in snapshot order.

    `row_estimates` holds TABLE_ROWS read at build time (`live_row_estimates`):
    a value overrides the snapshot's `row_estimate`, None falls back to it, and a
    base table missing from it was dropped after the snapshot (`TABLE_GONE`).

    `include` / `exclude` hold `table.column` keys (Spec 05 `columns.yaml`
    `value_index` later feeds them). `exclude` always wins; `include` only lifts
    the length, name and comment rules: key columns, views, the tenant rule and
    the big-table index rule still apply. The big-table rule comes last because
    it is the only one an index can fix.
    """
    include, exclude = set(include), set(exclude)
    tenant = tenant_column.lower() if tenant_column else None
    decisions: list[ColumnDecision] = []
    for table in tables:
        names = {c.name.lower(): c.name for c in table.columns}
        key_columns = {name.lower() for fk in table.foreign_keys for name in fk.columns}
        if tenant is not None:
            key_columns.add(tenant)
        table_tenant = names.get(tenant) if tenant is not None else None
        estimate = table.row_estimate
        gone = False
        if row_estimates is not None and table.table_type != "VIEW":
            if table.name not in row_estimates:
                gone = True
            else:
                live = row_estimates[table.name]
                estimate = estimate if live is None else live
        big = estimate is not None and estimate > max_rows
        path: ScanPath = "big_table" if big else "normal"
        table_reason: SkipReason | None = None
        if table.table_type == "VIEW":
            table_reason = "VIEW"
        elif gone:
            table_reason = "TABLE_GONE"
        elif tenant is not None and table_tenant is None:
            table_reason = "NO_TENANT_KEY"
        for column in table.columns:
            if column.data_type not in TEXT_TYPES:
                continue
            key = f"{table.name}.{column.name}"
            reason: SkipReason | None
            if key in exclude:
                reason = "EXCLUDED"
            elif table_reason is not None:
                reason = table_reason
            else:
                reason = _column_reason(column, key_columns, included=key in include)
                if (
                    reason is None
                    and big
                    and not has_loose_scan_index(table, column.name, table_tenant)
                ):
                    reason = "BIG_TABLE_NO_INDEX"
            decisions.append(ColumnDecision(table.name, column.name, table_tenant, reason, path))
    return decisions


def normalize_value(value: str) -> str:
    """NFKC, case-folded, whitespace collapsed: `"ＷeChat  支付"` -> `"wechat 支付"`."""
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


@dataclass(frozen=True)
class QueryTerms:
    grams: tuple[str, ...]  # substrings for exact lookup, longest first
    spans: tuple[str, ...]  # whole word runs for fuzzy lookup


def query_terms(
    text: str, *, min_len: int = 2, max_len: int = 16, max_grams: int | None = None
) -> QueryTerms:
    """Include spaces and punctuation in exact candidates, e.g. New York or A-10.

    Only fuzzy matches split on word boundaries. Keeping long exact candidates
    first gives callers a deterministic order when opting into a smaller budget.
    """
    normalized = normalize_value(text)
    spans = tuple(dict.fromkeys(run for run in _WORD.findall(normalized) if len(run) >= min_len))
    grams: dict[str, None] = {}
    for length in range(min(len(normalized), max_len), min_len - 1, -1):
        for start in range(len(normalized) - length + 1):
            if max_grams is not None and len(grams) >= max_grams:
                return QueryTerms(tuple(grams), spans)
            grams[normalized[start : start + length]] = None
    return QueryTerms(tuple(grams), spans)
