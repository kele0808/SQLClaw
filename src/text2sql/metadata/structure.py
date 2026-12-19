"""Table families and common columns derived from a snapshot (Spec 02 M9).

Pure functions over the collected structure: no data access, nothing stored,
nothing added to the content hash. Specs 03 and 08 use the result to fold
isomorphic tables (shards, backups, yearly copies) into one entry and to list
repeated audit columns once instead of once per table, the two compressions
that ReFoRCE (table grouping) and DBCC (audit-column extraction) report as the
biggest context savings on enterprise schemas.
"""

import math
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from text2sql.metadata.snapshot import TableData

# One or more trailing suffixes that mark a copy or shard of one logical table:
# t_order_202401, t_order_2024_01, t_order_01, t_order_bak, t_order_his ...
_FAMILY_SUFFIX = re.compile(
    r"^(?P<stem>.+?)(?:_(?:\d{1,8}|bak|backup|old|tmp|temp|copy|his|history|archive|arch))+$",
    re.IGNORECASE,
)

# A column is "common" when at least this many base tables, and at least this
# share of all base tables, have a column with the same name and data type.
MIN_COMMON_TABLES = 5
COMMON_TABLE_RATIO = 0.5


@dataclass(frozen=True)
class TableFamily:
    stem: str
    representative: str
    members: tuple[str, ...]  # sorted by name, includes the representative


@dataclass(frozen=True)
class StructureSummary:
    families: tuple[TableFamily, ...]
    common_columns: tuple[str, ...]

    def family_of(self, table: str) -> TableFamily | None:
        for family in self.families:
            if table in family.members:
                return family
        return None


def family_stem(table_name: str) -> str:
    """`t_order_2024_01` -> `t_order`; names without a family suffix are their own stem."""
    match = _FAMILY_SUFFIX.match(table_name)
    return (match.group("stem") if match else table_name).lower()


def _signature(table: TableData) -> tuple[tuple[str, str], ...]:
    ordered = sorted(table.columns, key=lambda c: c.ordinal_position)
    return tuple((c.name.lower(), c.data_type) for c in ordered)


def table_families(tables: Sequence[TableData]) -> tuple[TableFamily, ...]:
    """Group base tables with the same stem and exactly the same columns.

    Requiring identical columns (name and type, in order) means two tables are
    never folded together unless one could stand in for the other.
    """
    groups: dict[tuple[str, tuple[tuple[str, str], ...]], list[str]] = defaultdict(list)
    for table in tables:
        if table.table_type == "BASE TABLE":
            groups[(family_stem(table.name), _signature(table))].append(table.name)
    families = []
    for (stem, _), names in groups.items():
        if len(names) < 2:
            continue
        names.sort()
        plain = [name for name in names if name.lower() == stem]
        # Prefer the table without a suffix; otherwise the last shard by name.
        representative = plain[0] if plain else names[-1]
        families.append(TableFamily(stem=stem, representative=representative, members=tuple(names)))
    return tuple(sorted(families, key=lambda f: f.stem))


def common_columns(
    tables: Sequence[TableData],
    *,
    min_tables: int = MIN_COMMON_TABLES,
    ratio: float = COMMON_TABLE_RATIO,
) -> tuple[str, ...]:
    """Column names repeated across most base tables (audit, soft-delete, tenant columns).

    Primary-key columns are never common: they identify rows and must stay in
    every table's own description.
    """
    base = [t for t in tables if t.table_type == "BASE TABLE"]
    threshold = max(min_tables, math.ceil(ratio * len(base)))
    counts: dict[tuple[str, str], int] = defaultdict(int)
    primary: set[str] = set()
    for table in base:
        for column in table.columns:
            counts[(column.name.lower(), column.data_type)] += 1
            if column.is_primary:
                primary.add(column.name.lower())
    names = {name for (name, _), count in counts.items() if count >= threshold}
    return tuple(sorted(names - primary))


def summarize_structure(tables: Sequence[TableData]) -> StructureSummary:
    return StructureSummary(families=table_families(tables), common_columns=common_columns(tables))
