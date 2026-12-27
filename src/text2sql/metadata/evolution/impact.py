"""Attribute breakage to a specific event even when several keys change on one table."""

from collections import Counter, defaultdict, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from text2sql.graph.loader import compatible_types
from text2sql.metadata.evolution.diff import SchemaChange
from text2sql.metadata.snapshot import ObjectType, SchemaSnapshot
from text2sql.release.bundle import ReleaseBundle
from text2sql.semantic.catalog import Key


@dataclass(frozen=True)
class ImpactItem:
    object_type: ObjectType
    object_key: str
    reason_code: str
    caused_by: str


@dataclass(frozen=True)
class ImpactReport:
    items: tuple[ImpactItem, ...]
    affected_examples: tuple[tuple[str, str], ...]


def _proof(index: Mapping[str, Any] | None) -> frozenset[str]:
    if not index or any(p is not None for p in index.get("sub_parts", ())):
        return frozenset()
    return frozenset(c.lower() for c in index["columns"])


def _roots(
    change: SchemaChange,
    snapshot: SchemaSnapshot,
    bundle: ReleaseBundle | None,
    proofs: dict[str, Counter[frozenset[str]]],
) -> dict[Key, str]:
    key = change.object_key
    roots: dict[Key, str] = {}
    if change.kind in ("TABLE_REMOVED", "TABLE_RENAMED"):
        reason = "RENAMED" if change.after else "TABLE_REMOVED"
        roots["TABLE", key] = reason
        table = snapshot.table(key)
        if table:
            for c in table.columns:
                roots["COLUMN", f"{key}.{c.name}"] = reason
    elif change.kind in ("COLUMN_REMOVED", "COLUMN_RENAMED"):
        roots["COLUMN", key] = "RENAMED" if change.after else "COLUMN_REMOVED"
    elif change.kind == "COLUMN_TYPE_CHANGED" and change.before and change.after:
        if not compatible_types(change.before["data_type"], change.after["data_type"]):
            roots["COLUMN", key] = "TYPE_CHANGED"
    elif bundle and change.kind in ("UNIQUE_INDEX_REMOVED", "PRIMARY_KEY_CHANGED"):
        lost = _proof(change.before)
        if lost and proofs[key][lost] <= 0:
            for edge in bundle.join_graph.all_edges():
                if (
                    edge.to.table == key
                    and "HUMAN_CONFIRMED" not in edge.evidence
                    and lost == frozenset(c.lower() for c in edge.to.columns)
                ):
                    roots["EDGE", edge.id] = "UNIQUENESS_LOST"
    return roots


def impact_by_event(
    changes: Sequence[SchemaChange], snapshot: SchemaSnapshot, bundle: ReleaseBundle | None
) -> list[ImpactReport]:
    """A development release may contain a snapshot alone, without semantic dependencies."""
    dependents: dict[Key, set[Key]] = defaultdict(set)
    if bundle:
        for edge in bundle.join_graph.all_edges():
            for end in (edge.from_, edge.to):
                for col in end.columns:
                    dependents["COLUMN", f"{end.table}.{col}"].add(("EDGE", edge.id))
        for obj, deps in bundle.semantic.dependencies().items():
            for dep in deps:
                dependents[dep].add(obj)
    # Evaluate the final set of proofs, including equivalent replacement indexes.
    proofs: dict[str, Counter[frozenset[str]]] = defaultdict(Counter)
    for t in snapshot.tables:
        for idx in t.indexes:
            if idx.is_unique:
                proofs[t.name][_proof(idx.model_dump())] += 1
    for change in changes:
        if change.kind in ("UNIQUE_INDEX_REMOVED", "PRIMARY_KEY_CHANGED"):
            proofs[change.object_key][_proof(change.before)] -= 1
    for change in changes:
        if change.kind in ("UNIQUE_INDEX_ADDED", "PRIMARY_KEY_CHANGED"):
            proofs[change.object_key][_proof(change.after)] += 1

    reports = []
    examples = (
        {e.id: bundle.semantic.example_dependencies(e.id) for e in bundle.semantic.examples()}
        if bundle
        else {}
    )
    for change in changes:
        reasons = _roots(change, snapshot, bundle, proofs)
        pending = deque(reasons)
        while pending:
            key = pending.popleft()
            for obj in sorted(dependents[key]):
                if obj not in reasons:
                    reasons[obj] = reasons[key] if obj[0] == "EDGE" else "DEPENDS_ON_STALE"
                    pending.append(obj)
        items = tuple(
            ImpactItem(*obj, reason, change.object_key) for obj, reason in reasons.items()
        )
        affected = []
        if reasons:
            for example, deps in examples.items():
                matches = deps.intersection(reasons)
                if matches:
                    _, cause = min(matches, key=lambda k: (k[0] not in ("METRIC", "DIMENSION"), k))
                    affected.append((example, cause))
        reports.append(ImpactReport(items, tuple(affected)))
    return reports


def combine(reports: Sequence[ImpactReport]) -> ImpactReport:
    return ImpactReport(
        tuple(dict.fromkeys(item for r in reports for item in r.items)),
        tuple(sorted({ex for r in reports for ex in r.affected_examples})),
    )


def analyze_impact(changes: Sequence[SchemaChange], bundle: ReleaseBundle) -> ImpactReport:
    return combine(impact_by_event(changes, bundle.snapshot, bundle))
