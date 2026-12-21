"""Resolve base objects through SQLGlot scopes against a pinned snapshot."""

from dataclasses import dataclass

from sqlglot import MappingSchema, exp
from sqlglot.errors import OptimizeError
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope

from text2sql.execution.errors import GatewayError
from text2sql.metadata.snapshot import SchemaSnapshot
from text2sql.metadata.stale import StaleSet


@dataclass(frozen=True)
class ResolvedObjects:
    query: exp.Query
    tables: frozenset[str]
    columns: frozenset[str]


def _canonicalize_tables(query: exp.Query, snapshot: SchemaSnapshot, stale: StaleSet) -> set[str]:
    found = set()
    for scope in traverse_scope(query):
        for alias, (source_node, source) in scope.selected_sources.items():
            if not isinstance(source, exp.Table):
                continue
            if not isinstance(source_node, exp.Table) or not isinstance(
                source.this, exp.Identifier
            ):
                raise GatewayError("UNKNOWN_TABLE", "OBJECT", "expected a snapshot table")
            table = snapshot.table(source.name)
            if not table:
                raise GatewayError(
                    "UNKNOWN_TABLE", "OBJECT", "table is absent from the pinned snapshot"
                )
            if stale.is_stale("TABLE", table.name):
                raise GatewayError("STALE_OBJECT", "OBJECT", "table is stale")
            if table.name != source.name:
                # Preserve the source's implicit name as an alias for qualifiers.
                if not source.alias:
                    source.set("alias", exp.TableAlias(this=exp.to_identifier(alias, quoted=True)))
                source.set("this", exp.to_identifier(table.name, quoted=True))
            found.add(table.name)
    return found


def _base_source(scope: Scope, alias: str) -> exp.Table | None:
    current: Scope | None = scope
    while current is not None:
        source = current.sources.get(alias)
        if source is not None:
            return source if isinstance(source, exp.Table) else None
        if not current.can_be_correlated:
            break
        current = current.parent
    return None


def resolve_objects(tree: exp.Query, snapshot: SchemaSnapshot, stale: StaleSet) -> ResolvedObjects:
    query = tree.copy()
    try:
        tables = _canonicalize_tables(query, snapshot, stale)
        # MySQL columns and SELECT aliases are case-insensitive. Table names
        # and table aliases keep their original casing in the scope tree.
        for item in query.find_all(exp.Column, exp.Alias):
            key = "alias" if isinstance(item, exp.Alias) else "this"
            name = item.args.get(key)
            if isinstance(name, exp.Identifier):
                name.set("this", name.name.lower())
        mapping: dict[str, object] = {
            t.name: {c.name.lower(): "TEXT" for c in t.columns}
            for t in snapshot.tables
            if t.name in tables
        }
        qualified = qualify(
            query, dialect="mysql", schema=MappingSchema(mapping, dialect="mysql", normalize=False)
        )
        columns = set()
        for scope in traverse_scope(qualified):
            for column in scope.columns:
                target = _base_source(scope, column.table)
                if target is None or column.is_star:
                    continue
                resolved = snapshot.column(target.name, column.name)
                if resolved is None:
                    raise GatewayError(
                        "UNKNOWN_COLUMN", "OBJECT", "column is absent from the pinned snapshot"
                    )
                key = f"{target.name}.{resolved.name}"
                if stale.column_or_table_stale(key):
                    raise GatewayError("STALE_OBJECT", "OBJECT", "column is stale")
                columns.add(key)
    except (OptimizeError, RecursionError):
        raise GatewayError("UNKNOWN_COLUMN", "OBJECT", "cannot resolve SQL columns") from None
    return ResolvedObjects(qualified, frozenset(tables), frozenset(columns))
