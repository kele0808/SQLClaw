"""Bind query references to the pinned release."""

from collections import deque

from text2sql.graph.models import JoinStep
from text2sql.graph.path_finder import tree_from_edges
from text2sql.metadata.snapshot import ObjectType
from text2sql.planner.context import CompileContext, PlanError, PlanErrorCode, PlanOption
from text2sql.planner.logical_plan import DimensionBinding, ResolvedFilter
from text2sql.planner.query_ir import Assumption, DimensionRef, Filter
from text2sql.semantic.models import FilterDef


class BindingError(ValueError):
    def __init__(self, code: PlanErrorCode, path: str, options: tuple[PlanOption, ...] = ()):
        super().__init__(code)
        self.error = PlanError(
            code,
            code,
            path,
            options,
            code
            not in {
                "CLARIFICATION_PENDING",
                "AMBIGUOUS_JOIN_ROLE",
                "OBJECT_STALE",
                "TENANT_KEY_FORBIDDEN",
                "SENSITIVE_COLUMN_FORBIDDEN",
                "UNSUPPORTED_ON_VERSION",
            },
        )


def declared_filter(table: str, definition: FilterDef) -> ResolvedFilter:
    value = definition.value
    values = value if isinstance(value, tuple) else () if value is None else (value,)
    return ResolvedFilter(
        f"{definition.table or table}.{definition.column}", definition.operator.upper(), values
    )


class Resolver:
    def __init__(self, ctx: CompileContext):
        self.ctx = ctx
        self.model = ctx.bundle.semantic
        self.graph = ctx.bundle.join_graph
        self.assumptions: list[Assumption] = []

    def note(self, assumption: Assumption) -> None:
        if assumption not in self.assumptions:
            self.assumptions.append(assumption)

    def check(self, kind: ObjectType, key: str, path: str, *, dependencies: bool = True) -> None:
        keys = {(kind, key)}
        if dependencies:
            keys.update(self.model.dependencies().get((kind, key), ()))
        if any(
            self.ctx.stale.is_stale(t, k)
            or (t == "COLUMN" and self.ctx.stale.column_or_table_stale(k))
            for t, k in keys
        ):
            raise BindingError("OBJECT_STALE", path)

    def forward(self, anchor: str) -> dict[str, list[tuple[JoinStep, ...]]]:
        paths: dict[str, list[tuple[JoinStep, ...]]] = {anchor: [()]}
        pending = deque([anchor])
        while pending:
            source = pending.popleft()
            for step in self.graph.outgoing(source):
                if step.direction != "FORWARD":
                    continue
                length = len(paths[source][0]) + 1
                if step.to_table not in paths:
                    paths[step.to_table] = []
                    pending.append(step.to_table)
                found = paths[step.to_table]
                if not found or len(found[0]) == length:
                    for prefix in paths[source]:
                        if len(found) < 2:
                            found.append((*prefix, step))
        return paths

    def column(self, key: str, path: str, *, public: bool = False) -> None:
        table, _, column = key.partition(".")
        actual = self.ctx.bundle.snapshot.column(table, column)
        if not actual:
            raise BindingError("INVALID_FILTER", path)
        canonical = f"{self.graph.canonical(table)}.{actual.name}"
        self.check("COLUMN", canonical, path)
        annotation = self.model.column(canonical)
        if public:
            if annotation.role == "tenant_key":
                raise BindingError("TENANT_KEY_FORBIDDEN", path)
            if annotation.sensitivity != "NONE":
                raise BindingError("SENSITIVE_COLUMN_FORBIDDEN", path)
            if annotation.deprecated:
                raise BindingError("INVALID_FILTER", path)

    def verify_steps(self, steps: tuple[JoinStep, ...], path: str) -> None:
        for step in steps:
            self.check("EDGE", step.edge_id, path)
            edge = self.graph.edge(step.edge_id)
            for end in (edge.from_, edge.to):
                for column in end.columns:
                    self.column(f"{end.table}.{column}", path)

    def dimension(
        self,
        anchor: str,
        ref: DimensionRef,
        path: str,
        time_column: str,
        time_steps: tuple[JoinStep, ...],
    ) -> DimensionBinding:
        if ref.id == "time":
            return DimensionBinding("time", None, time_steps, None, time_column, ref.grain)
        try:
            definition = self.model.dimension(ref.id)
        except KeyError as exc:
            raise BindingError("UNKNOWN_DIMENSION", path) from exc
        if definition.status == "DEPRECATED":
            raise BindingError("OBJECT_DEPRECATED", path)
        self.check("DIMENSION", ref.id, path, dependencies=False)
        if definition.status != "VERIFIED":
            self.note(Assumption(type="DEFINITION_STATUS", value="口径未经业务确认", source=ref.id))
        source = definition.source
        label = f"{source.table}.{source.column}"
        key = f"{source.table}.{source.key_column}" if source.key_column else None
        for column in (label, key):
            if column:
                self.column(column, path, public=True)
        if source.table == anchor and not ref.join_role:
            return DimensionBinding(ref.id, None, (), key, label, None)
        paths = self.model.join_paths(ref.id, anchor)
        prefix: tuple[JoinStep, ...] = ()
        start = anchor
        if not paths:
            reachable = self.forward(anchor)
            roots = {p.from_table for p in definition.join_paths if p.from_table in reachable}
            if source.table in reachable:
                roots.add(source.table)
            if not roots:
                raise BindingError("NO_JOIN_PATH", path)
            distance = min(len(reachable[root][0]) for root in roots)
            shortest = [
                (root, steps)
                for root in sorted(roots)
                for steps in reachable[root]
                if len(steps) == distance
            ]
            if len(shortest) != 1:
                raise BindingError("AMBIGUOUS_JOIN_ROLE", path)
            start, prefix = shortest[0]
            paths = self.model.join_paths(ref.id, start)
            if not paths and start == source.table and not ref.join_role:
                self.verify_steps(prefix, path)
                return DimensionBinding(ref.id, None, prefix, key, label, None)
        options = tuple(PlanOption(p.role, p.label) for p in paths)
        if ref.join_role:
            chosen = next((p for p in paths if p.role == ref.join_role), None)
            if not chosen:
                raise BindingError("UNKNOWN_JOIN_ROLE", path, options)
        else:
            chosen = paths[0] if len(paths) == 1 else next((p for p in paths if p.default), None)
            if not chosen:
                raise BindingError("AMBIGUOUS_JOIN_ROLE", path, options)
            if len(paths) > 1:
                self.note(Assumption(type="DEFAULT_JOIN_ROLE", value=chosen.label, source=ref.id))
        steps = prefix + tree_from_edges(self.graph, start, chosen.edges).steps
        self.verify_steps(steps, path)
        return DimensionBinding(ref.id, chosen.role, steps, key, label, None)

    def filter(
        self,
        anchor: str,
        item: Filter,
        path: str,
        time_column: str,
        time_steps: tuple[JoinStep, ...],
    ) -> ResolvedFilter:
        if item.column:
            column = item.column
            table = column.partition(".")[0]
            self.column(column, path, public=True)
            paths = self.forward(anchor).get(table, [])
            if len(paths) != 1:
                raise BindingError("INVALID_FILTER", path)
            steps = paths[0]
            self.verify_steps(steps, path)
        elif item.dimension:
            dim = self.dimension(
                anchor,
                DimensionRef(
                    id=item.dimension,
                    join_role=item.join_role,
                    grain="DAY" if item.dimension == "time" else None,
                ),
                path,
                time_column,
                time_steps,
            )
            if dim.grain:
                raise BindingError("INVALID_FILTER", path)
            steps = dim.steps
            column = (dim.key_column if item.match_on == "key" else None) or dim.label_column
        else:
            raise BindingError("INVALID_FILTER", path)
        op = item.op
        count = len(item.values)
        if (
            (op in {"IS_NULL", "IS_NOT_NULL"} and count != 0)
            or (op in {"IN", "NOT_IN"} and count == 0)
            or (op == "BETWEEN" and count != 2)
            or (op not in {"IS_NULL", "IS_NOT_NULL", "IN", "NOT_IN", "BETWEEN"} and count != 1)
            or any(v is None for v in item.values)
            or (op == "CONTAINS" and not isinstance(item.values[0], str))
        ):
            raise BindingError("INVALID_FILTER", path)
        values = list(item.values)
        enum = self.model.enum(column)
        if enum and item.dimension and values:
            self.check("ENUM", column, path)
            if enum.status == "DEPRECATED":
                raise BindingError("OBJECT_DEPRECATED", path)
            if enum.status != "VERIFIED":
                self.note(
                    Assumption(type="DEFINITION_STATUS", value="口径未经业务确认", source=column)
                )
            for index, value in enumerate(values):
                matches = {
                    v.code
                    for v in enum.values
                    if value == v.code or isinstance(value, str) and value in (v.label, *v.synonyms)
                }
                if len(matches) != 1:
                    raise BindingError(
                        "UNKNOWN_ENUM_VALUE",
                        path,
                        tuple(PlanOption(str(v.code), v.label) for v in enum.values),
                    )
                values[index] = matches.pop()
        return ResolvedFilter(column, op, tuple(values), steps)
