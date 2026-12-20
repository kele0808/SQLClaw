"""Bind each semantic reference to one schema snapshot and verified join graph."""

from collections import Counter, defaultdict, deque
from collections.abc import Iterable

from text2sql.core.config import get_settings
from text2sql.graph.models import JoinGraph
from text2sql.graph.path_finder import tree_from_edges
from text2sql.metadata.snapshot import ColumnInfo, SchemaSnapshot
from text2sql.semantic import examples
from text2sql.semantic.catalog import Key, SemanticModel
from text2sql.semantic.models import (
    ColumnAnnotation,
    DimensionDef,
    Kind,
    MetricDef,
    Reviewed,
    SemanticDefinitions,
    SemanticIssue,
    SemanticLoadError,
)

_INTEGERS = {"tinyint", "smallint", "mediumint", "int", "integer", "bigint"}
_NUMERIC = _INTEGERS | {"float", "double", "decimal", "numeric", "real"}
_TEXT = {"varchar", "char", "enum"}


class _Validator:
    def __init__(self, defs: SemanticDefinitions, snapshot: SchemaSnapshot, graph: JoinGraph):
        self.defs = defs
        self.snap = snapshot
        self.graph = graph
        self.issues: list[SemanticIssue] = []
        self.metrics = {m.name: m for m in defs.metrics}
        self.dimensions = {d.name: d for d in defs.dimensions}
        self.enums = {e.column: e for e in defs.enums}
        self.columns = {f"{t.name}.{c.name}": c for t in snapshot.tables for c in t.columns}
        self.tenants = {k for k, v in defs.columns.items() if v.role == "tenant_key"}
        self.anchors: dict[str, str] = {}
        self.deps: dict[Key, set[Key]] = defaultdict(set)
        self.samples: dict[str, set[Key]] = {}
        self.edges = {e.id: e for e in graph.all_edges()}
        self.domains = {d.name for d in defs.model.domains}

    def error(self, kind: Kind, name: str, code: str, detail: str) -> None:
        self.issues.append(SemanticIssue(kind, name, code, detail))

    def unique(self, kind: Kind, names: Iterable[str]) -> None:
        for name, count in Counter(names).items():
            if count > 1:
                self.error(
                    kind, name, "EXAMPLE_ID" if kind == "EXAMPLE" else "DUPLICATE_NAME", "duplicate"
                )

    def review(self, kind: Kind, name: str, obj: Reviewed) -> None:
        owner = (obj.owner or "").strip().casefold()
        reviewer = (obj.reviewer or "").strip().casefold()
        if obj.status == "VERIFIED" and (
            not owner or not reviewer or owner == reviewer or not obj.reviewed_at
        ):
            self.error(kind, name, "REVIEW_INCOMPLETE", "independent dated review required")
        if self.domains and obj.domain is not None and obj.domain not in self.domains:
            self.error(kind, name, "UNKNOWN_DOMAIN", obj.domain)

    def column(self, kind: Kind, name: str, key: str, *, count: bool = False) -> ColumnInfo | None:
        table = key.partition(".")[0]
        col = self.columns.get(key)
        if not col:
            code = "UNKNOWN_TABLE" if self.snap.table(table) is None else "UNKNOWN_COLUMN"
            self.error(kind, name, code, key)
            return None
        annotation = self.defs.columns.get(key, ColumnAnnotation())
        if kind in ("METRIC", "DIMENSION", "ENUM"):
            deps = self.deps[kind, name]
            deps.update({("COLUMN", key), ("TABLE", table)})
            if annotation.deprecated:
                self.error(kind, name, "DEPRECATED_COLUMN_USED", key)
            if kind != "ENUM" and key in self.enums:
                deps.add(("ENUM", key))
        if kind in ("METRIC", "DIMENSION", "DEFAULTS"):
            if annotation.sensitivity != "NONE" and not count:
                self.error(kind, name, "SENSITIVE_COLUMN_USED", key)
            if key in self.tenants:
                self.error(kind, name, "TENANT_KEY_USED", key)
        return col

    def annotations(self) -> None:
        settings = get_settings()
        for key in self.columns:
            if key.lower().endswith(".tenant_id") and key not in self.tenants:
                self.error("COLUMN", key, "TENANT_KEY_MISSING", key)
        for key, a in self.defs.columns.items():
            col = self.column("COLUMN", key, key)
            if a.sensitivity == "PII" and not a.masking:
                self.error("COLUMN", key, "MASKING_REQUIRED", key)
            if a.private and (a.values or a.value_index):
                self.error("COLUMN", key, "VALUE_INDEX_SENSITIVE", key)
            if a.values and (
                not col
                or col.data_type not in _TEXT
                or a.value_index is False
                or key in self.enums
                or len(set(a.values)) != len(a.values)
                or len(a.values) > settings.value_index_max_distinct
                or any(
                    not v.strip() or len(v) > settings.value_index_max_value_length
                    for v in a.values
                )
            ):
                self.error("COLUMN", key, "DECLARED_VALUES_INVALID", key)
        for table, filters in self.defs.defaults.default_filters.items():
            if not self.snap.table(table):
                self.error("DEFAULTS", table, "UNKNOWN_TABLE", table)
            for condition in filters:
                if condition.table and condition.table != table:
                    self.error("DEFAULTS", table, "UNKNOWN_TABLE", condition.table)
                self.column("DEFAULTS", table, f"{table}.{condition.column}")

    def edge(self, key: Key, eid: str) -> None:
        edge = self.edges[eid]
        self.deps[key].add(("EDGE", eid))
        for end in (edge.from_, edge.to):
            self.deps[key].add(("TABLE", end.table))
            self.deps[key].update(("COLUMN", f"{end.table}.{col}") for col in end.columns)

    def forward_path(self, start: str, target: str) -> tuple[str, ...] | None:
        # The shortest path overall can contain a reverse edge. Time fields
        # require a forward-only search, independent of scoring or role hints.
        queue: deque[tuple[str, tuple[str, ...]]] = deque([(start, ())])
        visited = {start}
        while queue:
            table, path = queue.popleft()
            if table == target:
                return path
            if table not in self.graph.tables():
                continue
            for step in self.graph.outgoing(table):
                if step.direction == "FORWARD" and step.to_table not in visited:
                    visited.add(step.to_table)
                    queue.append((step.to_table, (*path, step.edge_id)))
        return None

    def simple(self, m: MetricDef) -> None:
        expr = m.expression
        if expr is None:
            raise ValueError("simple metric missing expression")
        anchor = expr.per.table if expr.per else expr.table
        self.anchors[m.name] = anchor
        inner = expr.per.aggregation if expr.per else expr.aggregation
        col = self.column(
            "METRIC",
            m.name,
            f"{expr.table}.{expr.column}",
            count=inner in ("count", "count_distinct"),
        )
        if col and inner in ("sum", "avg") and col.data_type not in _NUMERIC:
            self.error("METRIC", m.name, "AGGREGATION_TYPE", expr.column)
        if expr.per:
            eid = expr.per.via_edge
            edge = self.edges.get(eid)
            if not edge:
                self.error("METRIC", m.name, "UNKNOWN_EDGE", eid)
            elif edge.to.table == expr.table and edge.from_.table == anchor:
                self.error("METRIC", m.name, "PER_EDGE_FANS_OUT", eid)
            elif (edge.from_.table, edge.to.table) != (expr.table, anchor):
                self.error("METRIC", m.name, "PATH_BROKEN", eid)
            else:
                self.edge(("METRIC", m.name), eid)
        for item in m.filters:
            table = item.table or expr.table
            if table not in (anchor, expr.table):
                self.error("METRIC", m.name, "UNKNOWN_TABLE", table)
            self.column("METRIC", m.name, f"{table}.{item.column}")
        time = m.time_dimension
        table = time.table or anchor
        field = self.column("METRIC", m.name, f"{table}.{time.column}")
        path = self.forward_path(anchor, table)
        if path is None or not field or field.data_type not in {"date", "datetime", "timestamp"}:
            self.error("METRIC", m.name, "TIME_FIELD_UNREACHABLE", time.column)
        else:
            for eid in path:
                self.edge(("METRIC", m.name), eid)

    def ratio(self, m: MetricDef) -> None:
        for ref in (m.numerator, m.denominator):
            component = self.metrics.get(ref or "")
            if not component or component.type != "simple":
                self.error("METRIC", m.name, "RATIO_COMPONENT", str(ref))
                continue
            if m.status == "VERIFIED" and component.status != "VERIFIED":
                self.error("METRIC", m.name, "VERIFIED_DEPENDS_ON_UNVERIFIED", component.name)
            anchor = self.anchors[component.name]
            other = self.anchors.setdefault(m.name, anchor)
            time = component.time_dimension
            if anchor != other or (time.table or anchor, time.column) != (
                m.time_dimension.table or other,
                m.time_dimension.column,
            ):
                self.error("METRIC", m.name, "RATIO_TIME_MISMATCH", component.name)
            key: Key = ("METRIC", component.name)
            self.deps["METRIC", m.name].update({key, *self.deps[key]})

    def dimension(self, d: DimensionDef) -> None:
        for col in (d.source.column, d.source.key_column):
            if col:
                self.column("DIMENSION", d.name, f"{d.source.table}.{col}")
        defaults: set[str] = set()
        for path in d.join_paths:
            if path.default:
                if path.from_table in defaults:
                    self.error("DIMENSION", d.name, "MULTIPLE_DEFAULT_PATHS", path.from_table)
                defaults.add(path.from_table)
            if missing := set(path.edges) - self.edges.keys():
                self.error("DIMENSION", d.name, "UNKNOWN_EDGE", str(sorted(missing)))
                continue
            try:
                tree = tree_from_edges(self.graph, path.from_table, path.edges)
            except ValueError:
                self.error("DIMENSION", d.name, "PATH_BROKEN", path.role)
                continue
            if (tree.steps[-1].to_table if tree.steps else tree.root) != d.source.table:
                self.error("DIMENSION", d.name, "PATH_BROKEN", path.role)
            if not d.allows_fanout and any(s.fans_out for s in tree.steps):
                self.error("DIMENSION", d.name, "FANOUT_NOT_DECLARED", path.role)
            for eid in path.edges:
                self.edge(("DIMENSION", d.name), eid)

    def vocabulary(self) -> None:
        codes = set()
        synonyms: dict[str, set[str]] = defaultdict(set)
        for enum in self.defs.enums:
            self.review("ENUM", enum.column, enum)
            col = self.column("ENUM", enum.column, enum.column)
            for v in enum.values:
                if col and not (
                    (col.data_type in _INTEGERS and isinstance(v.code, int))
                    or (col.data_type in _TEXT and isinstance(v.code, str))
                ):
                    self.error("ENUM", enum.column, "ENUM_CODE_TYPE", str(v.code))
                ref = f"{enum.column}={v.code}"
                if ref in codes:
                    self.error("ENUM", enum.column, "DUPLICATE_NAME", ref)
                codes.add(ref)
                for alias in v.synonyms:
                    synonyms[alias].add(ref)
        candidates = {
            "table": self.graph.tables(),
            "metric": set(self.metrics),
            "dimension": set(self.dimensions),
            "enum_value": codes,
        }
        for term in self.defs.terms:
            if term.default is not None and term.default not in {c.ref for c in term.candidates}:
                self.error("TERM", term.term, "TERM_REF", term.default)
            for c in term.candidates:
                if c.ref not in candidates[c.kind]:
                    self.error("TERM", term.term, "TERM_REF", c.ref)
        for obj in (*self.defs.metrics, *self.defs.dimensions):
            for alias in obj.synonyms:
                synonyms[alias].add(obj.name)
        for name in synonyms.keys() - {t.term for t in self.defs.terms}:
            if len(synonyms[name]) > 1:
                self.issues.append(SemanticIssue("TERM", name, "SYNONYM_CONFLICT", name, "WARNING"))

    def build(self, acceptance: tuple[str, ...]) -> SemanticModel:
        self.unique("METRIC", (m.name for m in self.defs.metrics))
        self.unique("DIMENSION", (d.name for d in self.defs.dimensions))
        self.unique("ENUM", (e.column for e in self.defs.enums))
        self.unique("TERM", (t.term for t in self.defs.terms))
        self.unique("EXAMPLE", (ex.id for ex in self.defs.examples))
        self.annotations()
        self.vocabulary()
        for m in self.defs.metrics:
            self.review("METRIC", m.name, m)
            if m.type == "simple":
                self.simple(m)
        for m in self.defs.metrics:
            if m.type == "ratio":
                self.ratio(m)
        for d in self.defs.dimensions:
            self.review("DIMENSION", d.name, d)
            self.dimension(d)
        for ex in self.defs.examples:
            self.review("EXAMPLE", ex.id, ex)
            self.samples[ex.id] = examples.dependencies(
                ex, self.dimensions, self.deps, set(self.columns), self.tenants, self.issues
            )
            if examples.near_acceptance(ex.question, acceptance):
                self.issues.append(
                    SemanticIssue(
                        "EXAMPLE", ex.id, "EXAMPLE_NEAR_ACCEPTANCE", "similar question", "WARNING"
                    )
                )
        if any(i.severity == "ERROR" for i in self.issues):
            raise SemanticLoadError(tuple(self.issues))
        return SemanticModel(self.defs, self.anchors, self.deps, self.samples, tuple(self.issues))


def build_semantic_model(
    defs: SemanticDefinitions,
    snapshot: SchemaSnapshot,
    graph: JoinGraph,
    *,
    acceptance: tuple[str, ...] = (),
) -> SemanticModel:
    return _Validator(defs, snapshot, graph).build(acceptance)
