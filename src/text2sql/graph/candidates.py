"""Foreign key discovery proposes edges. It cannot authorize traversal."""

import re
from collections.abc import Sequence

from text2sql.graph.models import EdgeEnd, Evidence, JoinEdge, pairs
from text2sql.metadata.snapshot import SchemaSnapshot


def keys(snapshot: SchemaSnapshot, end: EdgeEnd) -> set[Evidence]:
    """Return exact, complete key evidence for this endpoint."""
    table = snapshot.table(end.table)
    names = {c.lower() for c in end.columns}
    if not table or not names or len(names) != len(end.columns):
        return set()
    return {
        "PRIMARY_KEY" if idx.is_primary else "UNIQUE_KEY"
        for idx in table.indexes
        if idx.is_unique
        and not any(p is not None for p in idx.sub_parts)
        and {c.lower() for c in idx.columns} == names
    }


def fk_candidates(snapshot: SchemaSnapshot, existing: Sequence[JoinEdge]) -> list[JoinEdge]:
    seen = {
        pairs(a, b)
        for e in existing
        for a, b in ((e.from_, e.to), (e.to, e.from_))
        if len(a.columns) == len(b.columns)
    }
    ids = {e.id for e in existing}
    result = []
    for table in snapshot.tables:
        for fk in table.foreign_keys:
            src = EdgeEnd(table=table.name, columns=fk.columns)
            dst = EdgeEnd(table=fk.ref_table, columns=fk.ref_columns)
            if pairs(src, dst) in seen:
                continue
            seen.add(pairs(src, dst))
            seen.add(pairs(dst, src))
            name = "_".join(t.removeprefix("t_") for t in (src.table, dst.table))
            name = re.sub("[^a-z0-9_]", "_", name.lower())[:64]
            if not re.match(r"^[a-z]", name):
                name = "fk_" + name[:61]
            eid = name
            index = 1
            while eid in ids:
                index += 1
                suffix = f"_{index}"
                eid = (
                    name[: -len(suffix)] + suffix if len(name) + len(suffix) > 64 else name + suffix
                )
            ids.add(eid)
            target = keys(snapshot, dst)
            evidence: list[Evidence] = ["FOREIGN_KEY"]
            if target:
                evidence.append("PRIMARY_KEY" if "PRIMARY_KEY" in target else "UNIQUE_KEY")
            result.append(
                JoinEdge(
                    id=eid,
                    from_=src,
                    to=dst,
                    join_role=name.upper(),
                    relation_type="ONE_TO_ONE" if target and keys(snapshot, src) else "MANY_TO_ONE",
                    evidence=tuple(evidence),
                    status="CANDIDATE",
                    description="" if target else "目标列不唯一，需人工确认基数",
                )
            )
    return result
