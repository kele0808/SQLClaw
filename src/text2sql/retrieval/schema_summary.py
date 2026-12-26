"""Build progressively richer schema context without exposing raw DDL."""

from collections import defaultdict
from collections.abc import Sequence
from typing import Literal

from sqlalchemy.orm import Session

from text2sql.llm.sanitizer import describe_column, visible_comment
from text2sql.metadata.snapshot import TableInfo
from text2sql.metadata.stale import StaleSet
from text2sql.metadata.structure import summarize_structure
from text2sql.release.bundle import ReleaseBundle


def _row_scale(rows: int | None) -> str:
    if rows is None:
        return "行数未知"
    return "0 行" if rows == 0 else f"约 10^{len(str(rows)) - 1} 行"


def build_schema_summary(
    bundle: ReleaseBundle,
    stale: StaleSet,
    *,
    level: Literal[1, 2, 3],
    tables: Sequence[str] = (),
    session: Session | None = None,
) -> str:
    """Filter first so a stale shard cannot represent a live table family."""
    selected = set(tables)
    live: dict[str, TableInfo] = {}
    for table in bundle.snapshot.tables:
        if (selected and table.name not in selected) or stale.is_stale("TABLE", table.name):
            continue
        columns = tuple(
            c
            for c in table.columns
            if not stale.is_stale("COLUMN", f"{table.name}.{c.name}")
            and not bundle.semantic.column(f"{table.name}.{c.name}").deprecated
        )
        live[table.name] = table.model_copy(update={"columns": columns})

    lines = []
    suffixes: dict[str, str] = {}
    if level == 1:
        summary = summarize_structure(tuple(live.values()))
        if summary.common_columns:
            lines.append("公共列 " + "、".join(summary.common_columns))
        for family in summary.families:
            others = [name for name in family.members if name != family.representative]
            suffixes[family.representative] = f"（另有 {len(others)} 张同构表：{others[0]}…）"
            for name in others:
                del live[name]

    groups: dict[tuple[str, ...], list[str]] = defaultdict(list)
    visible = {name: {c.name for c in table.columns} for name, table in live.items()}
    for name, table in sorted(live.items()):
        group = groups[bundle.semantic.domain_of_table(name)]
        comment = visible_comment(session, bundle.datasource_id, name, table)
        label = f"{name} {_row_scale(table.row_estimate)} {comment}".rstrip()
        if level >= 2:
            for index in table.indexes:
                # A partial composite key must never appear as a unique key.
                if index.is_primary and visible[name].issuperset(index.columns):
                    label += f" PK({','.join(index.columns)})"
        group.append(label + suffixes.get(name, ""))
        if level == 3:
            for column in table.columns:
                annotation = bundle.semantic.column(f"{name}.{column.name}")
                group.append(
                    "  " + describe_column(session, bundle.datasource_id, name, column, annotation)
                )

    for domains, entries in sorted(groups.items()):
        if domains:
            lines.append("业务域 " + "、".join(domains))
        lines.extend(entries)
    if level >= 2:
        # The graph already excludes unverified edges. Also remove edges
        # whose endpoints were filtered by this particular context scope.
        for edge in bundle.join_graph.without(stale).all_edges():
            if all(
                end.table in visible and visible[end.table].issuperset(end.columns)
                for end in (edge.from_, edge.to)
            ):
                left, right = edge.from_, edge.to
                lines.append(
                    f"{edge.id} {edge.join_role} {left.table}({','.join(left.columns)})"
                    f" -> {right.table}({','.join(right.columns)})"
                )
    return "\n".join(lines)
