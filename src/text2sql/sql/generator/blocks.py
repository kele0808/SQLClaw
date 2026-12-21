"""Render one aggregation at its anchor grain."""

from collections.abc import Mapping
from typing import cast

from sqlglot import exp

from text2sql.planner.context import CompileContext
from text2sql.planner.logical_plan import DimensionBinding, MetricBlock, ResolvedFilter
from text2sql.planner.query_ir import Scalar, TimeUnit
from text2sql.planner.resolution import declared_filter


def ident(name: str) -> str:
    return exp.to_identifier(name, quoted=True).sql(dialect="mysql")


def column(key: str, aliases: Mapping[str, str]) -> str:
    table, _, name = key.partition(".")
    return f"{ident(aliases[table])}.{ident(name)}"


def scalar(value: Scalar) -> str:
    if isinstance(value, str):
        # Hex encoding preserves the literal even with NO_BACKSLASH_ESCAPES.
        return f"_utf8mb4 X'{value.encode('utf-8').hex()}'"
    return exp.convert(value).sql(dialect="mysql")


def predicate(left: str, item: ResolvedFilter) -> str:
    op = item.operator
    if op in {"IS_NULL", "IS_NOT_NULL"}:
        return f"{left} {op.replace('_', ' ')}"
    if op == "CONTAINS":
        needle = cast(str, item.values[0]).replace("!", "!!").replace("%", "!%").replace("_", "!_")
        return f"{left} LIKE {scalar('%' + needle + '%')} ESCAPE '!'"
    values = tuple(scalar(v) for v in item.values)
    if op in {"IN", "NOT_IN"}:
        return f"{left} {op.replace('_', ' ')} ({', '.join(values)})"
    if op == "BETWEEN":
        return f"{left} BETWEEN {values[0]} AND {values[1]}"
    return f"{left} {op} {values[0]}"


def aggregate(operator: str, value: str) -> str:
    if operator == "count_distinct":
        return f"COUNT(DISTINCT {value})"
    return f"{operator.upper()}({value})"


def dimension_names(binding: DimensionBinding) -> tuple[str, ...]:
    return (
        (f"{binding.dimension}_key", binding.dimension)
        if binding.key_column
        else (binding.dimension,)
    )


def time_bucket(field: str, unit: TimeUnit) -> str:
    if unit == "WEEK":
        return f"CONCAT(LEFT(YEARWEEK({field}, 3), 4), '-W', RIGHT(YEARWEEK({field}, 3), 2))"
    if unit == "QUARTER":
        return f"CONCAT(YEAR({field}), '-Q', QUARTER({field}))"
    pattern = {"DAY": "%Y-%m-%d", "MONTH": "%Y-%m", "YEAR": "%Y"}[unit]
    return f"DATE_FORMAT({field}, '{pattern}')"


def render_block(
    block: MetricBlock, ctx: CompileContext, nested: tuple[str, str] | None = None
) -> str:
    defaults = ctx.bundle.semantic.defaults.default_filters
    graph = ctx.bundle.join_graph
    aliases = {block.anchor: "t0"}
    joins = []
    for step in (*block.inner_joins, *block.left_joins):
        aliases[step.to_table] = f"t{len(aliases)}"
        edge = graph.edge(step.edge_id)
        start, end = (edge.from_, edge.to) if step.direction == "FORWARD" else (edge.to, edge.from_)
        conditions = [
            f"{column(f'{start.table}.{a}', aliases)} = {column(f'{end.table}.{b}', aliases)}"
            for a, b in zip(start.columns, end.columns, strict=True)
        ]
        conditions.extend(
            predicate(column(f"{end.table}.{f.column}", aliases), declared_filter(end.table, f))
            for f in defaults.get(end.table, ())
        )
        join = "INNER" if step in block.inner_joins else "LEFT"
        joins.append(
            f"{join} JOIN {ident(end.table)} AS {ident(aliases[end.table])} ON "
            + " AND ".join(conditions)
        )
    if pre := block.pre_aggregate:
        edge = graph.edge(pre.step.edge_id)
        source = edge.from_.table
        inside = {source: "p"}
        keys = [column(f"{source}.{c}", inside) for c in edge.from_.columns]
        projected = [f"{key} AS k{i}" for i, key in enumerate(keys)]
        projected.append(f"{aggregate(pre.aggregation, column(pre.column, inside))} AS v")
        filters = (*pre.filters, *(declared_filter(source, f) for f in defaults.get(source, ())))
        sub = f"SELECT {', '.join(projected)} FROM {ident(source)} AS p"  # noqa: S608
        if filters:
            sub += " WHERE " + " AND ".join(predicate(column(f.column, inside), f) for f in filters)
        sub += " GROUP BY " + ", ".join(keys)
        on = [
            f"p0.k{i} = {column(f'{block.anchor}.{name}', aliases)}"
            for i, name in enumerate(edge.to.columns)
        ]
        joins.append(f"LEFT JOIN ({sub}) AS p0 ON " + " AND ".join(on))
    select: list[str] = []
    group = []
    for dim in block.dimensions:
        fields = [column(c, aliases) for c in (dim.key_column, dim.label_column) if c]
        if dim.grain:
            fields = [time_bucket(fields[0], dim.grain)]
        group.extend(fields)
        select.extend(
            f"{field} AS {ident(name)}"
            for field, name in zip(fields, dimension_names(dim), strict=True)
        )
    for measure in block.measures:
        value = "p0.v" if measure.is_preaggregated else column(measure.column, aliases)
        if measure.conditions:
            tests = " AND ".join(
                predicate(column(f.column, aliases), f) for f in measure.conditions
            )
            value = f"CASE WHEN {tests} THEN {value} END"
        select.append(f"{aggregate(measure.aggregation, value)} AS {ident(measure.output_name)}")
    conditions = [
        predicate(column(f.column, aliases), f)
        for f in (
            *block.filters,
            *(declared_filter(block.anchor, d) for d in defaults.get(block.anchor, ())),
        )
    ]
    if block.window and block.time_column:
        lower, upper = block.window
        field = column(block.time_column, aliases)
        conditions.extend(
            (f"{field} >= '{lower.isoformat(sep=' ')}'", f"{field} < '{upper.isoformat(sep=' ')}'")
        )
    if nested:
        name, sql = nested
        binding = next(d for d in block.dimensions if d.dimension == name)
        col = column(binding.key_column or binding.label_column, aliases)
        key = ident(dimension_names(binding)[0])
        conditions.append(f"{col} IN (SELECT n1.k FROM (SELECT n0.{key} AS k FROM ({sql}) n0) n1)")  # noqa: S608
    text = f"SELECT {', '.join(select)} FROM {ident(block.anchor)} AS t0"  # noqa: S608
    if joins:
        text += " " + " ".join(joins)
    if conditions:
        text += " WHERE " + " AND ".join(conditions)
    if group:
        text += " GROUP BY " + ", ".join(group)
    return text
