"""Bounded simple paths with shared-prefix merging (Spec 04 §4.6)."""

from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from heapq import nsmallest

from text2sql.graph.models import JoinGraph, JoinStep
from text2sql.graph.scorer import score

type Path = tuple[JoinStep, ...]


@dataclass(frozen=True)
class JoinTree:
    root: str
    steps: Path
    tables: frozenset[str]
    score: float


@dataclass(frozen=True)
class Found:
    trees: tuple[JoinTree, ...]


@dataclass(frozen=True)
class Ambiguous:
    alternatives: tuple[JoinTree, ...]
    differing_roles: tuple[str, ...]


@dataclass(frozen=True)
class NotFound:
    unreachable: tuple[str, ...]


type PathResult = Found | Ambiguous | NotFound


def _paths(
    graph: JoinGraph,
    start: str,
    target: str,
    hints: Collection[str],
    visited: frozenset[str],
    prefix: Path = (),
) -> Iterator[Path]:
    if start == target:
        loops = [
            s
            for s in graph.outgoing(start)
            if s.to_table == start
            and s.direction == "FORWARD"
            and graph.edge(s.edge_id).join_role in hints
            and len(prefix) < 4
        ]
        if loops:
            for step in loops:
                yield (*prefix, step)
        else:
            yield prefix
        return
    if len(prefix) >= 4:
        return
    for step in graph.outgoing(start):
        if step.to_table not in visited:
            yield from _paths(
                graph, step.to_table, target, hints, visited | {step.to_table}, (*prefix, step)
            )


def _merge(tree: Path, path: Path) -> Path | None:
    # A shared arrival must use the same incoming edge. Otherwise the union
    # needs an extra alias or contains a cycle and is not a tree.
    arrivals = {s.to_table: s for s in tree if s.from_table != s.to_table}
    extra = []
    for step in path:
        if step in tree:
            continue
        if step.to_table in arrivals and step.from_table != step.to_table:
            return None
        extra.append(step)
    return (*tree, *extra)


def _tree(graph: JoinGraph, root: str, steps: Path, hints: Collection[str]) -> JoinTree:
    return JoinTree(
        root, steps, frozenset({root, *(s.to_table for s in steps)}), score(graph, steps, hints)
    )


def tree_from_edges(graph: JoinGraph, root: str, edge_ids: Sequence[str]) -> JoinTree:
    root = graph.canonical(root)
    current = root
    visited = {root}
    steps = []
    if root not in graph.tables():
        raise ValueError("unknown root")
    for eid in edge_ids:
        try:
            step = graph.step(eid, current)
        except KeyError as exc:
            raise ValueError(f"unknown edge {eid}") from exc
        if (step.to_table in visited and current != step.to_table) or step in steps:
            raise ValueError("cyclic path")
        steps.append(step)
        current = step.to_table
        visited.add(current)
    return _tree(graph, root, tuple(steps), ())


def _ambiguity(graph: JoinGraph, trees: list[JoinTree], hints: Collection[str]) -> Ambiguous | None:
    best = trees[0]
    alternatives = [best]
    roles: set[str] = set()
    for other in trees[1:]:
        if len(other.steps) != len(best.steps):
            continue
        difference = {s.edge_id for s in best.steps} ^ {s.edge_id for s in other.steps}
        changed = {graph.edge(eid).join_role for eid in difference}
        if changed and changed.isdisjoint(hints):
            alternatives.append(other)
            roles.update(changed)
            if len(alternatives) == 3:
                break
    if roles:
        return Ambiguous(tuple(alternatives), tuple(sorted(roles)))
    return None


def connect_tables(
    graph: JoinGraph,
    root: str,
    targets: Sequence[str],
    *,
    role_hints: Collection[str] = (),
    max_steps: int = 6,
    max_candidates: int = 5,
) -> PathResult:
    if max_candidates < 1 or max_steps < 0:
        raise ValueError("invalid path limits")
    root = graph.canonical(root)
    if root not in graph.tables():
        return NotFound((root,))
    hints = frozenset(role_hints)
    names = tuple(dict.fromkeys(graph.canonical(t) for t in targets))
    paths = {}
    for name in names:
        paths[name] = nsmallest(
            3,
            _paths(graph, root, name, hints, frozenset({root})),
            key=lambda p: (len(p), -score(graph, p, hints), tuple(s.edge_id for s in p)),
        )
    missing = tuple(t for t in names if not paths[t])
    if missing:
        return NotFound(missing)
    # Prune partial products as early as possible. Each new table requires
    # at least one step even if all intermediate paths are shared.
    if len(set(names) - {root}) > max_steps:
        return NotFound(names)
    partial: set[Path] = {()}
    for options in paths.values():
        partial = {
            merged
            for prefix in partial
            for path in options
            if (merged := _merge(prefix, path)) is not None and len(merged) <= max_steps
        }
        if not partial:
            return NotFound(names)
    trees = sorted(
        (_tree(graph, root, path, hints) for path in partial),
        key=lambda t: (-t.score, tuple(s.edge_id for s in t.steps)),
    )
    return _ambiguity(graph, trees, hints) or Found(tuple(trees[:max_candidates]))
