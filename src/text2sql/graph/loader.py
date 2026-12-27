"""Collect all validation failures before exposing any graph to the planner."""

from collections.abc import Iterator
from pathlib import Path

import yaml
from pydantic import ValidationError

from text2sql.core.errors import JOIN_GRAPH_INVALID, AppError
from text2sql.graph.candidates import keys
from text2sql.graph.models import (
    CONSTRAINTS,
    ColumnPairs,
    EdgeEnd,
    JoinDefinitions,
    JoinEdge,
    JoinGraph,
    LoadIssue,
    pairs,
)
from text2sql.metadata.snapshot import SchemaSnapshot

_FAMILIES = (
    {"tinyint", "smallint", "mediumint", "int", "integer", "bigint"},
    {"decimal", "numeric", "float", "double", "real"},
    {"char", "varchar", "text", "tinytext", "mediumtext", "longtext", "enum", "set"},
    {"date", "datetime", "time", "timestamp", "year"},
)


def compatible_types(left: str, right: str) -> bool:
    """Use the same families for graph validation and schema drift."""
    types = {left.lower(), right.lower()}
    return len(types) == 1 or any(types <= family for family in _FAMILIES)


class JoinGraphLoadError(AppError):
    def __init__(self, issues: tuple[LoadIssue, ...]):
        self.issues = issues
        super().__init__(JOIN_GRAPH_INVALID, f"{len(issues)} join validation errors", 422)


def load_join_definitions(path: Path) -> JoinDefinitions:
    try:
        return JoinDefinitions.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (ValidationError, yaml.YAMLError) as exc:
        raise JoinGraphLoadError(
            (LoadIssue(None, "INVALID_YAML", f"invalid {path.name}"),)
        ) from exc


def _canonical(snapshot: SchemaSnapshot, end: EdgeEnd) -> EdgeEnd:
    table = snapshot.table(end.table)
    if not table:
        return end
    names = {c.name.lower(): c.name for c in table.columns}
    return EdgeEnd(table=table.name, columns=tuple(names.get(c.lower(), c) for c in end.columns))


def _foreign_key(snapshot: SchemaSnapshot, edge: JoinEdge) -> bool:
    table = snapshot.table(edge.from_.table)
    if not table:
        return False
    for fk in table.foreign_keys:
        src = EdgeEnd(table=table.name, columns=fk.columns)
        dst = _canonical(snapshot, EdgeEnd(table=fk.ref_table, columns=fk.ref_columns))
        if pairs(src, dst) == pairs(edge.from_, edge.to):
            return True
    return False


def _issues(snapshot: SchemaSnapshot, e: JoinEdge) -> Iterator[LoadIssue]:
    src, dst = e.from_, e.to
    if not src.columns or len(src.columns) != len(dst.columns):
        yield LoadIssue(e.id, "COLUMN_COUNT_MISMATCH", "expected nonempty column pairs")
        return
    for end in (src, dst):
        if not snapshot.table(end.table):
            yield LoadIssue(e.id, "UNKNOWN_TABLE", end.table)
            continue
        for name in end.columns:
            if not snapshot.column(end.table, name):
                yield LoadIssue(e.id, "UNKNOWN_COLUMN", f"{end.table}.{name}")
    for a, b in zip(src.columns, dst.columns, strict=True):
        left, right = snapshot.column(src.table, a), snapshot.column(dst.table, b)
        if left and right and not compatible_types(left.data_type, right.data_type):
            yield LoadIssue(e.id, "TYPE_INCOMPATIBLE", f"{a} and {b}")

    evidence = set(e.evidence)
    if e.status == "VERIFIED" and (not (e.confirmed_by or "").strip() or not e.confirmed_at):
        yield LoadIssue(e.id, "CONFIRMATION_MISSING", "missing reviewer or date")
    if not evidence.intersection(CONSTRAINTS | {"HUMAN_CONFIRMED"}):
        yield LoadIssue(e.id, "INFERRED_EVIDENCE_ONLY", "inference alone cannot verify an edge")
    # A source-side key proves the second half of a 1:1 relationship only.
    proven = keys(snapshot, dst)
    for end in (dst, src) if e.relation_type == "ONE_TO_ONE" else (dst,):
        found = keys(snapshot, end)
        if not found:
            code = (
                "UNIQUENESS_HUMAN_ONLY"
                if "HUMAN_CONFIRMED" in evidence
                else "UNIQUENESS_NOT_PROVEN"
            )
            yield LoadIssue(e.id, code, end.table)
        proven.update(found)
    if "FOREIGN_KEY" in evidence and _foreign_key(snapshot, e):
        proven.add("FOREIGN_KEY")
    for missing in sorted(evidence.intersection(CONSTRAINTS) - proven):
        yield LoadIssue(e.id, "EVIDENCE_MISMATCH", missing)


def _bridge_valid(snapshot: SchemaSnapshot, table: str, edges: list[JoinEdge]) -> bool:
    found = snapshot.table(table)
    if not found:
        return False
    outgoing = [edge for edge in edges if edge.status == "VERIFIED" and edge.from_.table == table]
    columns = {name for e in outgoing for name in e.from_.columns}
    return len(outgoing) == 2 and any(
        i.is_primary and i.columns and set(i.columns) <= columns for i in found.indexes
    )


def build_join_graph(
    defs: JoinDefinitions, snapshot: SchemaSnapshot, *, version_id: int | None = None
) -> JoinGraph:
    errors: list[LoadIssue] = []
    warnings: list[LoadIssue] = []
    edges = []
    ids: set[str] = set()
    seen: set[ColumnPairs] = set()
    # Verified rows take precedence over draft duplicates regardless of file order.
    for edge in sorted(defs.edges, key=lambda e: e.status != "VERIFIED"):
        e = edge.model_copy(
            update={"from_": _canonical(snapshot, edge.from_), "to": _canonical(snapshot, edge.to)}
        )
        problems = errors if e.status == "VERIFIED" else warnings
        if e.id in ids:
            problems.append(LoadIssue(e.id, "DUPLICATE_ID", e.id))
        ids.add(e.id)
        if len(e.from_.columns) == len(e.to.columns):
            if pairs(e.from_, e.to) in seen:
                problems.append(LoadIssue(e.id, "DUPLICATE_EDGE", "repeated column pairs"))
            seen.update({pairs(e.from_, e.to), pairs(e.to, e.from_)})
        for issue in _issues(snapshot, e):
            if issue.code == "UNIQUENESS_HUMAN_ONLY":
                warnings.append(issue)
            else:
                problems.append(issue)
        edges.append(e)
    bridges = []
    for name in defs.bridge_tables:
        table = snapshot.table(name)
        if not table or not _bridge_valid(snapshot, table.name, edges):
            errors.append(LoadIssue(None, "BRIDGE_INVALID", name))
        else:
            bridges.append(table.name)
    if errors:
        raise JoinGraphLoadError(tuple(errors))
    normalized = JoinDefinitions(edges=tuple(edges), bridge_tables=tuple(bridges))
    return JoinGraph(snapshot, normalized, tuple(warnings), version_id)
