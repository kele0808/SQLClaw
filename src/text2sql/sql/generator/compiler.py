"""Compile logical blocks to version-checked MySQL SELECT statements."""

from collections import OrderedDict
from copy import deepcopy
from threading import Lock

from sqlglot import exp, parse_one

from text2sql.planner.context import (
    CompileContext,
    Compiled,
    CompiledQuery,
    CompileOutcome,
    MetricLineage,
    PlanFailed,
    Planned,
)
from text2sql.planner.logical_plan import LogicalPlan, MetricBlock
from text2sql.planner.planner import plan_query
from text2sql.planner.query_ir import QueryIR
from text2sql.planner.resolution import BindingError
from text2sql.sql.dialect.capabilities import capabilities_for, capability_violations
from text2sql.sql.generator.blocks import aggregate, ident, render_block, scalar
from text2sql.sql.generator.composition import compose
from text2sql.sql.generator.derived import DerivedExpressionError, compile_derived
from text2sql.sql.generator.ranking import rank


class CompilerInvariantError(RuntimeError):
    pass


def _render(plan: LogicalPlan, ctx: CompileContext) -> str:
    nested = (
        (plan.link_dimension, _render(plan.nested, ctx))
        if plan.nested and plan.link_dimension
        else None
    )
    result = compose(plan, tuple(render_block(block, ctx, nested) for block in plan.blocks))
    refs = {c.ref: c.name for c in plan.output_columns if c.kind != "DIMENSION_KEY"}
    refs.update({c.name: c.name for c in plan.output_columns})
    metrics = {
        c.ref: exp.column(c.name, table="r", quoted=True)
        for c in plan.output_columns
        if c.kind in {"METRIC", "OFFSET_METRIC"}
    }
    if plan.derived:
        expressions = []
        for index, item in enumerate(plan.derived):
            try:
                expr = compile_derived(item.expr, metrics).sql(dialect="mysql")
            except DerivedExpressionError as exc:
                raise BindingError("INVALID_DERIVED_EXPR", f"/derived/{index}") from exc
            expressions.append(f"{expr} AS {ident(item.name)}")
        result = f"SELECT r.*, {', '.join(expressions)} FROM ({result}) AS r"  # noqa: S608
    if plan.having:
        visible = {c.ref for c in plan.output_columns if c.kind != "WINDOW"}
        checks = []
        for index, condition in enumerate(plan.having):
            if condition.by not in visible and condition.by not in {
                c.name for c in plan.output_columns if c.kind != "WINDOW"
            }:
                raise BindingError("UNKNOWN_REFERENCE", f"/having/{index}")
            checks.append(f"r.{ident(refs[condition.by])} {condition.op} {scalar(condition.value)}")
        result = f"SELECT r.* FROM ({result}) AS r WHERE {' AND '.join(checks)}"  # noqa: S608
    result = rank(result, plan, ctx)
    projected = ", ".join(f"o.{ident(c.name)}" for c in plan.output_columns)
    result = f"SELECT {projected} FROM ({result}) AS o"  # noqa: S608
    if top := plan.top_n:
        # NULLs sort last in both implementations, so they cannot change
        # the rank of any non-NULL row. Filter rank and NULL in one layer.
        result += f" WHERE o.{ident(refs[top.by])} IS NOT NULL AND o.`_t2s_rank` <= {top.n}"
    ordered = [(refs[s.by], s.order) for s in plan.sort]
    seen = {name for name, _ in ordered}
    keys = {c.ref for c in plan.output_columns if c.kind == "DIMENSION_KEY"}
    order = ordered + [
        (c.name, "ASC")
        for c in plan.output_columns
        if c.name not in seen
        and (c.kind == "DIMENSION_KEY" or (c.kind == "DIMENSION_LABEL" and c.ref not in keys))
    ]
    if order:
        result += " ORDER BY " + ", ".join(
            f"o.{ident(name)} IS NULL, o.{ident(name)} {direction}" for name, direction in order
        )
    return result + f" LIMIT {plan.limit}"


def _lineage(block: MetricBlock, ctx: CompileContext) -> tuple[MetricLineage, ...]:
    steps = (*block.inner_joins, *block.left_joins)
    if block.pre_aggregate:
        steps = (*steps, block.pre_aggregate.step)
    keys = {
        f"{end.table}.{col}"
        for step in steps
        for edge in (ctx.bundle.join_graph.edge(step.edge_id),)
        for end in (edge.from_, edge.to)
        for col in end.columns
    }
    tables = {block.anchor, *(s.from_table for s in steps), *(s.to_table for s in steps)}
    defaults = ctx.bundle.semantic.defaults.default_filters
    common = [*block.filters]
    if block.pre_aggregate:
        common.extend(block.pre_aggregate.filters)
    lineage = []
    for m in block.measures:
        columns = {m.column, *keys, *(f.column for f in (*common, *m.conditions))}
        if block.time_column:
            columns.add(block.time_column)
        for dim in block.dimensions:
            columns.add(dim.label_column)
            if dim.key_column:
                columns.add(dim.key_column)
        columns.update(f"{table}.{f.column}" for table in tables for f in defaults.get(table, ()))
        filters = [f"{f.column} {f.operator} {f.values}" for f in (*common, *m.conditions)]
        filters.extend(
            f"{table}.{f.column} {f.operator} {f.value}"
            for table in sorted(tables)
            for f in defaults.get(table, ())
        )
        source = m.column
        if m.is_preaggregated and block.pre_aggregate:
            source = f"{aggregate(block.pre_aggregate.aggregation, source)} PER {block.anchor}"
        lineage.append(
            MetricLineage(
                m.output_name,
                tuple(sorted(tables)),
                tuple(sorted(columns)),
                aggregate(m.aggregation, source),
                tuple(filters),
                block.time_column,
                block.window,
                ctx.bundle.release_id,
            )
        )
    return tuple(lineage)


def compile_plan(plan: LogicalPlan, ctx: CompileContext) -> CompiledQuery:
    sql = _render(plan, ctx)
    tree = parse_one(sql, read="mysql")
    violations = capability_violations(tree, capabilities_for(ctx.bundle.db_version))
    if not isinstance(tree, exp.Select) or violations:
        raise CompilerInvariantError(f"unexpected compiled SQL features: {violations}")
    blocks = (*plan.blocks, *(plan.nested.blocks if plan.nested else ()))
    edges = {s.edge_id for b in blocks for s in (*b.inner_joins, *b.left_joins)}
    edges.update(b.pre_aggregate.step.edge_id for b in blocks if b.pre_aggregate)
    return CompiledQuery(
        sql,
        "mysql",
        ctx.bundle.db_version,
        frozenset(t.name for t in tree.find_all(exp.Table)),
        tuple(sorted(edges)),
        plan.output_columns,
        tuple(item for b in blocks for item in _lineage(b, ctx)),
        plan.assumptions,
    )


_cache: OrderedDict[tuple[object, ...], CompileOutcome] = OrderedDict()
_cache_lock = Lock()


def compile_ir(ir: QueryIR, ctx: CompileContext) -> CompileOutcome:
    bundle = ctx.bundle
    # Isolate stores that may assign the same numeric release ID and retain
    # the presentation fields excluded by canonical_ir_hash.
    key = (
        bundle.release_id,
        bundle.datasource_id,
        bundle.snapshot.content_hash,
        bundle.join_graph.all_edges(),
        bundle.semantic.content_hash,
        bundle.db_version,
        ctx.stale.keys,
        ctx.as_of,
        ctx.max_limit,
        ir.model_dump_json(),
    )
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return deepcopy(_cache[key])
    output = _compile(ir, ctx)
    with _cache_lock:
        _cache[key] = deepcopy(output)
        if len(_cache) > 256:
            _cache.popitem(last=False)
    return output


def _compile(ir: QueryIR, ctx: CompileContext) -> CompileOutcome:
    result = plan_query(ir, ctx)
    if not isinstance(result, Planned):
        return result
    try:
        return Compiled(result.ir, compile_plan(result.plan, ctx))
    except BindingError as exc:
        return PlanFailed((exc.error,))
