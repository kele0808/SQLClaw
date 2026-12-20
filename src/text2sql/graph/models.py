"""Validated join relationships and a read-only view of their traversals."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

import networkx as nx
from pydantic import BaseModel, Field

from text2sql.metadata.snapshot import SchemaSnapshot
from text2sql.metadata.stale import StaleSet

type Evidence = Literal[
    "FOREIGN_KEY",
    "PRIMARY_KEY",
    "UNIQUE_KEY",
    "HUMAN_CONFIRMED",
    "NAME_MATCH",
    "VALUE_INCLUSION",
    "QUERY_LOG",
]
type Direction = Literal["FORWARD", "REVERSE"]
type EdgeStatus = Literal["CANDIDATE", "VERIFIED", "DEPRECATED"]
type ColumnPairs = tuple[str, str, tuple[tuple[str, str], ...]]
CONSTRAINTS = frozenset({"PRIMARY_KEY", "UNIQUE_KEY", "FOREIGN_KEY"})


class EdgeEnd(BaseModel, frozen=True, extra="forbid"):
    table: str = Field(min_length=1)
    columns: tuple[str, ...]


class JoinEdge(BaseModel, frozen=True, extra="forbid", populate_by_name=True):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")
    from_: EdgeEnd = Field(validation_alias="from", serialization_alias="from")
    to: EdgeEnd
    relation_type: Literal["MANY_TO_ONE", "ONE_TO_ONE"]
    join_role: str = Field(pattern=r"^[A-Z][A-Z0-9_]{2,63}$")
    evidence: tuple[Evidence, ...]
    status: EdgeStatus
    confirmed_by: str | None = None
    confirmed_at: date | None = None
    description: str = ""


class JoinDefinitions(BaseModel, frozen=True, extra="forbid"):
    version: Literal[1] = 1
    bridge_tables: tuple[str, ...] = ()
    edges: tuple[JoinEdge, ...]


@dataclass(frozen=True)
class LoadIssue:
    edge_id: str | None
    code: str
    message: str


@dataclass(frozen=True)
class JoinStep:
    edge_id: str
    from_table: str
    to_table: str
    direction: Direction
    fans_out: bool


def pairs(left: EdgeEnd, right: EdgeEnd) -> ColumnPairs:
    # Sort pairs together. Sorting each end independently would accept crossed joins.
    return (
        left.table,
        right.table,
        tuple(
            sorted((a.lower(), b.lower()) for a, b in zip(left.columns, right.columns, strict=True))
        ),
    )


class JoinGraph:
    def __init__(
        self,
        snapshot: SchemaSnapshot,
        defs: JoinDefinitions,
        warnings: tuple[LoadIssue, ...] = (),
        version_id: int | None = None,
    ) -> None:
        self.version_id = version_id
        self.warnings = warnings
        self._snapshot = snapshot
        self._bridges = defs.bridge_tables
        self._edges = {e.id: e for e in defs.edges if e.status == "VERIFIED"}
        self._graph: nx.MultiDiGraph[str] = nx.MultiDiGraph()
        self._graph.add_nodes_from(t.name for t in snapshot.tables)
        self._by_columns: dict[ColumnPairs, JoinStep] = {}
        for edge in self._edges.values():
            self._add(edge, edge.from_, edge.to, "FORWARD")
            self._add(edge, edge.to, edge.from_, "REVERSE")
        nx.freeze(self._graph)

    def _add(self, edge: JoinEdge, start: EdgeEnd, end: EdgeEnd, direction: Direction) -> None:
        step = JoinStep(
            edge.id,
            start.table,
            end.table,
            direction,
            direction == "REVERSE" and edge.relation_type == "MANY_TO_ONE",
        )
        self._graph.add_edge(start.table, end.table, key=(edge.id, direction), step=step)
        self._by_columns[pairs(start, end)] = step

    def canonical(self, table: str) -> str:
        found = self._snapshot.table(table)
        return found.name if found else table

    def edge(self, edge_id: str) -> JoinEdge:
        return self._edges[edge_id]

    def edges_between(self, a: str, b: str) -> list[JoinEdge]:
        return list(
            dict.fromkeys(
                self.edge(s.edge_id) for s in self.outgoing(a) if s.to_table == self.canonical(b)
            )
        )

    def outgoing(self, table: str) -> Iterator[JoinStep]:
        for _, _, data in self._graph.out_edges(self.canonical(table), data=True):
            yield data["step"]

    def step(self, edge_id: str, from_table: str) -> JoinStep:
        edge = self.edge(edge_id)
        start = self.canonical(from_table)
        if start == edge.from_.table:
            return self._by_columns[pairs(edge.from_, edge.to)]
        if start == edge.to.table:
            return self._by_columns[pairs(edge.to, edge.from_)]
        raise ValueError(f"{edge_id} is not incident to {from_table}")

    def find_edge_by_columns(
        self,
        left_table: str,
        left_columns: Sequence[str],
        right_table: str,
        right_columns: Sequence[str],
    ) -> JoinStep | None:
        if not left_columns or len(left_columns) != len(right_columns):
            return None
        left = EdgeEnd(table=self.canonical(left_table), columns=tuple(left_columns))
        right = EdgeEnd(table=self.canonical(right_table), columns=tuple(right_columns))
        return self._by_columns.get(pairs(left, right))

    def is_bridge(self, table: str) -> bool:
        return self.canonical(table) in self._bridges

    def tables(self) -> frozenset[str]:
        return frozenset(self._graph)

    def all_edges(self) -> tuple[JoinEdge, ...]:
        return tuple(self._edges.values())

    def without(self, stale: StaleSet) -> "JoinGraph":
        def usable(edge: JoinEdge) -> bool:
            return not stale.is_stale("EDGE", edge.id) and not any(
                stale.column_or_table_stale(f"{end.table}.{column}")
                for end in (edge.from_, edge.to)
                for column in end.columns
            )

        defs = JoinDefinitions(
            bridge_tables=self._bridges, edges=tuple(filter(usable, self.all_edges()))
        )
        return JoinGraph(self._snapshot, defs, self.warnings, self.version_id)
