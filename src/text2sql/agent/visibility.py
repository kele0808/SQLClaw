"""Build a request-local catalog without changing the cached release or STALE state."""

from dataclasses import replace

from pydantic import ValidationError

from text2sql.execution.errors import GatewayError
from text2sql.graph.models import JoinDefinitions, JoinGraph
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle
from text2sql.semantic.loader import build_semantic_model
from text2sql.semantic.models import ExampleDef


class TableScope:
    """Keep authorization separate from freshness and from the planner's repairable errors."""

    def __init__(self, bundle: ReleaseBundle, permitted: frozenset[str]):
        model = bundle.semantic
        original = bundle.join_graph
        self.tables = original.tables() & permitted
        self.original = original
        self.edges = tuple(
            e
            for e in original.all_edges()
            if e.from_.table in self.tables and e.to.table in self.tables
        )
        self.edge_ids = {e.id for e in self.edges}
        self.denied_metrics = {
            m.name
            for m in model.metrics(include_deprecated=True)
            if any(
                kind == "TABLE" and key not in self.tables
                for kind, key in model.dependencies()["METRIC", m.name]
            )
        }
        dimensions = model.dimensions(include_deprecated=True)
        self.denied_dimensions = {d.name for d in dimensions if d.source.table not in self.tables}
        self.anchors = {
            m.name: model.anchor_table(m.name) for m in model.metrics(include_deprecated=True)
        }
        self.paths = {d.name: d.join_paths for d in dimensions}

    def _denied_path(self, dimension: str, role: str | None, anchors: set[str]) -> bool:
        # A role may be declared from several anchors. Check only applicable paths
        # and never silently substitute a different path for a denied default.
        paths = self.paths.get(dimension, ())
        if role:
            paths = tuple(p for p in paths if p.role == role)
        for anchor in anchors:
            direct = [p for p in paths if p.from_table == anchor]
            selected = [p for p in direct if p.default] or direct
            if selected and not any(self.edge_ids.issuperset(p.edges) for p in selected):
                return True
        return bool(role and paths and not any(self.edge_ids.issuperset(p.edges) for p in paths))

    def check(self, ir: QueryIR) -> None:
        """Check every untrusted proposal before lookup, clarification or repair."""
        if not self.allows(ir):
            raise GatewayError("TABLE_ACCESS_REQUIRED", "PERMISSION", "请申请表权限")

    def allows(self, ir: QueryIR) -> bool:
        anchors: set[str] = set()
        for ref in ir.metrics:
            names = (ref,) if isinstance(ref, str) else (ref.id, ref.numerator, ref.denominator)
            if not self.denied_metrics.isdisjoint(names):
                return False
            anchors.update(self.anchors[n] for n in names if n in self.anchors)
        dimensions = [(d.id, d.join_role) for d in ir.dimensions]
        dimensions.extend((f.dimension, f.join_role) for f in ir.filters if f.dimension)
        if any(
            name in self.denied_dimensions or self._denied_path(name, role, anchors)
            for name, role in dimensions
        ):
            return False
        for item in [*ir.window, ir.top_n]:
            if item and not self.denied_dimensions.isdisjoint(item.partition_by):
                return False
        columns = [f.column for f in ir.filters]
        if ir.time_range:
            columns.append(ir.time_range.time_field)
        for column in columns:
            if column and self.original.canonical(column.partition(".")[0]) not in self.tables:
                return False
        if ir.fallback and (
            not self.tables.issuperset(ir.fallback.allowed_tables)
            or not self.edge_ids.issuperset(ir.fallback.allowed_join_edges)
        ):
            return False
        return not ir.source or (
            ir.source.link_dimension not in self.denied_dimensions and self.allows(ir.source.ir)
        )

    def _example_visible(self, example: ExampleDef) -> bool:
        # Stored example dependencies omit optional fields such as time overrides.
        try:
            ir = QueryIR.model_validate(example.ir)
        except ValidationError:
            return False
        return self.allows(ir)

    def project(self, bundle: ReleaseBundle) -> ReleaseBundle:
        snapshot = bundle.snapshot.model_copy(
            update={"tables": tuple(t for t in bundle.snapshot.tables if t.name in self.tables)}
        )
        joins = JoinDefinitions(
            bridge_tables=tuple(t for t in self.tables if self.original.is_bridge(t)),
            edges=self.edges,
        )
        graph = JoinGraph(snapshot, joins, version_id=self.original.version_id)
        defs = bundle.semantic.definitions()
        metrics = tuple(m for m in defs.metrics if m.name not in self.denied_metrics)
        dimensions = tuple(
            d.model_copy(
                update={
                    "join_paths": tuple(
                        p for p in d.join_paths if self.edge_ids.issuperset(p.edges)
                    )
                }
            )
            for d in defs.dimensions
            if d.name not in self.denied_dimensions
        )
        enums = tuple(e for e in defs.enums if e.column.partition(".")[0] in self.tables)
        allowed = {
            "metric": {m.name for m in metrics},
            "dimension": {d.name for d in dimensions},
            "table": self.tables,
            "enum_value": {f"{e.column}={v.code}" for e in enums for v in e.values},
        }
        filters = {t: f for t, f in defs.defaults.default_filters.items() if t in self.tables}
        scoped = defs.model_copy(
            update={
                "metrics": metrics,
                "dimensions": dimensions,
                "columns": {
                    k: v for k, v in defs.columns.items() if k.partition(".")[0] in self.tables
                },
                "enums": enums,
                "terms": tuple(
                    t for t in defs.terms if all(c.ref in allowed[c.kind] for c in t.candidates)
                ),
                "examples": tuple(e for e in defs.examples if self._example_visible(e)),
                "defaults": defs.defaults.model_copy(update={"default_filters": filters}),
            }
        )
        # Recompute dependencies after pruning optional join paths.
        semantic = build_semantic_model(scoped, snapshot, graph)
        return replace(bundle, snapshot=snapshot, join_graph=graph, semantic=semantic)
