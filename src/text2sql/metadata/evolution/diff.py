"""Structural comparison of immutable snapshots, independent of collection order."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from text2sql.metadata.snapshot import ColumnInfo, SchemaSnapshot, TableInfo

type ChangeKind = Literal[
    "TABLE_ADDED",
    "TABLE_REMOVED",
    "TABLE_RENAMED",
    "COLUMN_ADDED",
    "COLUMN_REMOVED",
    "COLUMN_RENAMED",
    "COLUMN_TYPE_CHANGED",
    "COLUMN_NULLABILITY_CHANGED",
    "COLUMN_DEFAULT_CHANGED",
    "COMMENT_CHANGED",
    "PRIMARY_KEY_CHANGED",
    "UNIQUE_INDEX_ADDED",
    "UNIQUE_INDEX_REMOVED",
    "INDEX_ADDED",
    "INDEX_REMOVED",
    "FOREIGN_KEY_ADDED",
    "FOREIGN_KEY_REMOVED",
    "VIEW_DEFINITION_CHANGED",
]
type Target = Literal["TABLE", "COLUMN"]


@dataclass(frozen=True)
class SchemaChange:
    kind: ChangeKind
    object_type: Target
    object_key: str
    before: Mapping[str, Any] | None
    after: Mapping[str, Any] | None


@dataclass(frozen=True)
class RenameMapping:
    object_type: Target
    old_key: str
    new_key: str


def _pairs[T: (TableInfo, ColumnInfo)](
    old: dict[str, T], new: dict[str, T], renames: dict[str, str], *, same_parent: bool = True
) -> Iterator[tuple[str, T | None, T | None]]:
    # Existing names always win over historical rename hints.
    remaining = dict(new)
    for key, left in sorted(old.items()):
        target = renames.get(key, key)
        if key in new or target in old:
            target = key
        right = remaining.pop(target, None)
        # An intermediate sync may have observed a drop. Matching names alone
        # would then silently attach the old dependencies to a different object.
        if same_parent and key == target and right and left.object_uuid != right.object_uuid:
            yield key, left, None
            yield key, None, right
        else:
            yield key, left, right
    for key, right in sorted(remaining.items()):
        yield key, None, right


def _comment(
    kind: Target, key: str, a: TableInfo | ColumnInfo, b: TableInfo | ColumnInfo
) -> Iterator[SchemaChange]:
    if a.comment != b.comment:
        yield SchemaChange(
            "COMMENT_CHANGED",
            kind,
            key,
            {"comment": a.comment},
            {
                "comment": b.comment,
                "review_required": bool(b.comment_flags),
                "flags": list(b.comment_flags),
            },
        )


def _columns(a: TableInfo, b: TableInfo, renames: dict[str, str]) -> Iterator[SchemaChange]:
    for name, left, right in _pairs(
        {c.name: c for c in a.columns},
        {c.name: c for c in b.columns},
        renames,
        same_parent=a.name == b.name,
    ):
        key = f"{a.name}.{name}"
        if left is None and right is not None:
            yield SchemaChange(
                "COLUMN_ADDED", "COLUMN", f"{b.name}.{name}", None, right.model_dump(mode="json")
            )
        elif right is None and left is not None:
            yield SchemaChange("COLUMN_REMOVED", "COLUMN", key, left.model_dump(mode="json"), None)
        elif left and right:
            if left.name != right.name:
                yield SchemaChange(
                    "COLUMN_RENAMED", "COLUMN", key, {"key": key}, {"key": f"{b.name}.{right.name}"}
                )
            fields: dict[ChangeKind, set[str]] = {
                "COLUMN_TYPE_CHANGED": {"data_type", "column_type", "character_set", "collation"},
                "COLUMN_DEFAULT_CHANGED": {"default_value"},
                "COLUMN_NULLABILITY_CHANGED": {"is_nullable"},
            }
            for kind, attrs in fields.items():
                before = left.model_dump(include=attrs)
                after = right.model_dump(include=attrs)
                if before != after:
                    yield SchemaChange(kind, "COLUMN", key, before, after)
            yield from _comment("COLUMN", key, left, right)


def _constraints(a: TableInfo, b: TableInfo) -> Iterator[SchemaChange]:
    def primary(t: TableInfo) -> dict[str, Any] | None:
        return next((i.model_dump(mode="json") for i in t.indexes if i.is_primary), None)

    if primary(a) != primary(b):
        yield SchemaChange("PRIMARY_KEY_CHANGED", "TABLE", a.name, primary(a), primary(b))
    # A changed definition under an unchanged index name is a removal and addition.
    for left, right, removed in ((a, b, True), (b, a, False)):
        for idx in sorted(set(left.indexes) - set(right.indexes), key=lambda i: i.name):
            if idx.is_primary:
                continue
            payload = idx.model_dump(mode="json")
            if removed:
                yield SchemaChange(
                    "UNIQUE_INDEX_REMOVED" if idx.is_unique else "INDEX_REMOVED",
                    "TABLE",
                    a.name,
                    payload,
                    None,
                )
            else:
                yield SchemaChange(
                    "UNIQUE_INDEX_ADDED" if idx.is_unique else "INDEX_ADDED",
                    "TABLE",
                    a.name,
                    None,
                    payload,
                )
        for fk in sorted(set(left.foreign_keys) - set(right.foreign_keys), key=lambda f: f.name):
            payload = fk.model_dump(mode="json")
            yield SchemaChange(
                "FOREIGN_KEY_REMOVED" if removed else "FOREIGN_KEY_ADDED",
                "TABLE",
                a.name,
                payload if removed else None,
                None if removed else payload,
            )
    if a.view != b.view:
        yield SchemaChange(
            "VIEW_DEFINITION_CHANGED",
            "TABLE",
            a.name,
            a.view.model_dump() if a.view else None,
            b.view.model_dump() if b.view else None,
        )


def diff_snapshots(
    old: SchemaSnapshot, new: SchemaSnapshot, renames: Sequence[RenameMapping] = ()
) -> list[SchemaChange]:
    if old.datasource_id != new.datasource_id:
        raise ValueError("cannot compare different datasources")
    hints = {r.old_key: r.new_key for r in renames if r.object_type == "TABLE"}
    changes = []
    for key, a, b in _pairs(
        {t.name: t for t in old.tables}, {t.name: t for t in new.tables}, hints
    ):
        if a is None and b is not None:
            changes.append(
                SchemaChange(
                    "TABLE_ADDED",
                    "TABLE",
                    key,
                    None,
                    b.model_dump(mode="json", exclude={"row_estimate"}),
                )
            )
        elif b is None and a is not None:
            changes.append(
                SchemaChange(
                    "TABLE_REMOVED",
                    "TABLE",
                    key,
                    a.model_dump(mode="json", exclude={"row_estimate"}),
                    None,
                )
            )
        elif a and b:
            if a.name != b.name:
                changes.append(
                    SchemaChange("TABLE_RENAMED", "TABLE", key, {"key": key}, {"key": b.name})
                )
            cols = {
                r.old_key.partition(".")[2]: r.new_key.partition(".")[2]
                for r in renames
                if r.object_type == "COLUMN"
                and r.old_key.startswith(a.name + ".")
                and r.new_key.startswith(b.name + ".")
            }
            changes.extend(_columns(a, b, cols))
            changes.extend(_comment("TABLE", key, a, b))
            changes.extend(_constraints(a, b))
    return changes
