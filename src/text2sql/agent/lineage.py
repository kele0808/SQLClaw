"""Recover output dependencies from the SQL actually executed by the gateway."""

from sqlglot import exp, parse_one
from sqlglot.lineage import lineage
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, build_scope

from text2sql.planner.context import MetricLineage
from text2sql.release.bundle import ReleaseBundle


def _row_sources(scope: Scope) -> set[str]:
    # COUNT(*) has no column leaf. Follow FROM/JOIN bindings only, since a
    # WITH clause can define additional relations the query never consumes.
    tables: set[str] = set()
    for _, source in scope.selected_sources.values():
        if isinstance(source, exp.Table):
            tables.add(source.name)
        elif isinstance(source, Scope):
            tables.update(_row_sources(source))
    for branch in scope.set_operation_scopes:
        tables.update(_row_sources(branch))
    return tables


def fallback_lineage(sql: str, bundle: ReleaseBundle) -> tuple[MetricLineage, ...]:
    schema: dict[str, object] = {
        t.name: {c.name: "UNKNOWN" for c in t.columns} for t in bundle.snapshot.tables
    }
    tree = qualify(parse_one(sql, read="mysql"), dialect="mysql", schema=schema, identify=False)
    root = build_scope(tree)
    if root is None:
        raise ValueError("expected a query")
    scopes = {id(scope.expression): scope for scope in root.traverse()}
    # Retain the original expression identities to resolve row dependencies
    # inside nested SELECTs without reparsing each subtree in isolation.
    outputs = lineage(
        None, tree, schema, dialect="mysql", scope=root, trim_selects=False, copy=False
    )
    result = []
    for name, node in outputs.items():
        tables: set[str] = set()
        columns: set[str] = set()
        aggregations: dict[str, None] = {}
        for part in node.walk():
            if isinstance(part.expression, exp.Table):
                table = part.expression.name
                tables.add(table)
                column = part.name.rsplit(".", 1)[-1].strip("`")
                columns.add(f"{table}.{column}")
            for agg in part.expression.find_all(exp.AggFunc):
                aggregations[agg.sql(dialect="mysql")] = None
                if not agg.find(exp.Column) and (scope := scopes.get(id(part.source))):
                    tables.update(_row_sources(scope))
        result.append(
            MetricLineage(
                name,
                tuple(sorted(tables)),
                tuple(sorted(columns)),
                ", ".join(aggregations),
                (),
                None,
                None,
                bundle.release_id,
            )
        )
    return tuple(result)
