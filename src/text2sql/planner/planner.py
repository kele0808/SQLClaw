"""Resolve IR into independently aggregated blocks before composing results."""

from collections.abc import Iterable
from dataclasses import replace

from text2sql.graph.models import JoinStep
from text2sql.planner.context import (
    CompileContext,
    OutputColumn,
    PlanError,
    PlanFailed,
    Planned,
    PlanOutcome,
    Unsupported,
)
from text2sql.planner.logical_plan import LogicalPlan, Measure, MetricBlock, PreAggregate
from text2sql.planner.query_ir import Assumption, MetricRef, QueryIR, TimeRange
from text2sql.planner.resolution import BindingError, Resolver, declared_filter
from text2sql.planner.time_planner import Window, resolve_time_range, shift_window
from text2sql.semantic.models import MetricDef


def _output_name(name: str, offset: str | None) -> str:
    return f"{name}__{offset}" if offset else name


def _merge_steps(paths: Iterable[tuple[JoinStep, ...]]) -> tuple[JoinStep, ...]:
    arrivals: dict[str, JoinStep] = {}
    for path in paths:
        for step in path:
            if step.from_table == step.to_table or (
                step.to_table in arrivals and arrivals[step.to_table] != step
            ):
                raise BindingError("AMBIGUOUS_JOIN_ROLE", "/dimensions")
            arrivals[step.to_table] = step
    return tuple(arrivals.values())


def _metric(resolver: Resolver, ref: MetricRef, path: str) -> tuple[MetricDef, ...]:
    name = ref if isinstance(ref, str) else ref.id
    try:
        definition = resolver.model.metric(name)
    except KeyError as exc:
        raise BindingError("UNKNOWN_METRIC", path) from exc
    if not isinstance(ref, str) and (
        definition.type,
        definition.numerator,
        definition.denominator,
    ) != ("ratio", ref.numerator, ref.denominator):
        raise BindingError("INVALID_RATIO_REF", path)
    components = [definition]
    if definition.type == "ratio" and definition.numerator and definition.denominator:
        components.extend(
            resolver.model.metric(n) for n in (definition.numerator, definition.denominator)
        )
    for metric in components:
        if metric.status == "DEPRECATED":
            raise BindingError("OBJECT_DEPRECATED", path)
        resolver.check("METRIC", metric.name, path)
        if metric.status != "VERIFIED":
            resolver.note(
                Assumption(type="METRIC_STATUS", value="口径未经业务确认", source=metric.name)
            )
    return tuple(components)


def _block(
    resolver: Resolver,
    ir: QueryIR,
    metric: MetricDef,
    window: Window | None,
    offset: str | None,
    path: str,
) -> MetricBlock:
    expression = metric.expression
    if expression is None:
        raise BindingError("UNKNOWN_METRIC", path)
    anchor = resolver.model.anchor_table(metric.name)
    time_column = ir.time_range.time_field if ir.time_range else None
    if not time_column:
        time_column = f"{metric.time_dimension.table or anchor}.{metric.time_dimension.column}"
        resolver.note(
            Assumption(
                type="DEFAULT_TIME_FIELD", value=f"按 {time_column} 统计", source=time_column
            )
        )
    table, _, column = time_column.partition(".")
    info = resolver.ctx.bundle.snapshot.column(table, column)
    available = resolver.forward(anchor)
    paths = available.get(table, [])
    if not info or info.data_type not in {"date", "datetime", "timestamp"} or len(paths) != 1:
        raise BindingError("INVALID_TIME_FIELD", "/time_range/time_field")
    resolver.column(time_column, "/time_range/time_field", public=True)
    time_steps = paths[0]
    resolver.verify_steps(time_steps, path)
    dimensions = tuple(
        resolver.dimension(anchor, d, f"/dimensions/{i}", time_column, time_steps)
        for i, d in enumerate(ir.dimensions)
    )
    filters = tuple(
        resolver.filter(anchor, f, f"/filters/{i}", time_column, time_steps)
        for i, f in enumerate(ir.filters)
    )
    inner = _merge_steps((time_steps, *(f.steps for f in filters)))
    joins = _merge_steps((inner, *(d.steps for d in dimensions)))
    if any(s.fans_out for s in joins):
        info_table = resolver.ctx.bundle.snapshot.table(anchor)
        if (
            expression.per
            or expression.aggregation != "count_distinct"
            or expression.table != anchor
            or not (
                info_table
                and any(
                    i.is_primary and i.columns == (expression.column,) for i in info_table.indexes
                )
            )
        ):
            raise BindingError("FANOUT_UNSAFE", path)
        resolver.note(
            Assumption(
                type="FANOUT_DISTINCT", value="按主键去重，各组之和可能大于总数", source=metric.name
            )
        )
    pre = None
    measure_filters = tuple(declared_filter(expression.table, f) for f in metric.filters)
    measure_column = f"{expression.table}.{expression.column}"
    if expression.per:
        step = resolver.graph.step(expression.per.via_edge, expression.table)
        pre = PreAggregate(
            step,
            measure_column,
            expression.per.aggregation,
            tuple(f for f in measure_filters if f.column.startswith(expression.table + ".")),
        )
        measure_filters = tuple(f for f in measure_filters if f not in pre.filters)
        resolver.verify_steps((step,), path)
    defaults = resolver.model.defaults.default_filters
    tables = {anchor, *(step.to_table for step in joins)}
    if pre:
        tables.add(pre.step.from_table)
    for name in sorted(tables):
        for definition in defaults.get(name, ()):
            resolver.column(f"{name}.{definition.column}", path)
            resolver.note(Assumption(type="DEFAULT_FILTER", value="已应用默认过滤", source=name))
    measure = Measure(
        _output_name(metric.name, offset),
        expression.aggregation,
        measure_column,
        measure_filters,
        pre is not None,
    )
    return MetricBlock(
        "",
        anchor,
        pre,
        inner,
        tuple(s for s in joins if s not in inner),
        dimensions,
        (measure,),
        time_column,
        window,
        offset,
        filters,
    )


def _columns(
    blocks: tuple[MetricBlock, ...], ratios: list[tuple[str, str, str]], ir: QueryIR
) -> tuple[OutputColumn, ...]:
    columns = []
    for dim in blocks[0].dimensions:
        if dim.key_column:
            columns.append(OutputColumn(f"{dim.dimension}_key", "DIMENSION_KEY", dim.dimension))
        columns.append(OutputColumn(dim.dimension, "DIMENSION_LABEL", dim.dimension))
    for b in blocks:
        for measure in b.measures:
            ref = measure.output_name
            if b.offset_name:
                ref = ref.removesuffix(f"__{b.offset_name}") + f"@{b.offset_name}"
            columns.append(
                OutputColumn(
                    measure.output_name, "OFFSET_METRIC" if b.offset_name else "METRIC", ref
                )
            )
    offsets = {b.offset_name for b in blocks if b.offset_name}
    for name, _, _ in ratios:
        offset = next((o for o in sorted(offsets) if name.endswith(f"__{o}")), None)
        columns.append(
            OutputColumn(
                name,
                "OFFSET_METRIC" if offset else "METRIC",
                name.removesuffix(f"__{offset}") + f"@{offset}" if offset else name,
            )
        )
    columns.extend(OutputColumn(d.name, "DERIVED", d.name) for d in ir.derived)
    columns.extend(OutputColumn(w.name, "WINDOW", w.name) for w in ir.window)
    return tuple(columns)


def plan_query(ir: QueryIR, ctx: CompileContext) -> PlanOutcome:
    if ir.clarification is not None:
        return PlanFailed((BindingError("CLARIFICATION_PENDING", "/clarification").error,))
    if ir.plan_mode == "FALLBACK_SQL":
        return (
            Unsupported(ir.fallback.reason, ir.fallback.detail)
            if ir.fallback
            else Unsupported("UNSUPPORTED_OPERATOR", "fallback requested")
        )
    if ir.time_offsets and any(d.id == "time" for d in ir.dimensions):
        return Unsupported("OFFSET_WITH_TIME_DIMENSION", "time dimension with offset")
    if ir.source and ir.source.ir.source:
        return Unsupported("NESTING_TOO_DEEP", "only one nested source is supported")
    ir = ir.model_copy(deep=True)
    resolver = Resolver(ctx)
    default_range = TimeRange.model_validate(
        resolver.model.defaults.default_time_range.model_dump()
    )
    implicit = ir.time_range is None
    if ir.time_range is None:
        ir.time_range = default_range
    # Planning materializes the default. Preserve its provenance on follow-up
    # only while it matches this release, and always regenerate the label.
    inherited = any(a.type == "DEFAULT_TIME_RANGE" for a in ir.assumptions)
    if implicit or (
        inherited and ir.time_range.model_copy(update={"time_field": None}) == default_range
    ):
        resolver.note(
            Assumption(type="DEFAULT_TIME_RANGE", value="采用默认时间范围", source="defaults")
        )
    try:
        window = resolve_time_range(ir.time_range, ctx.as_of)
        periods = [
            (None, window),
            *((o.name, shift_window(window, o)) for o in ir.time_offsets if window),
        ]
    except ValueError:
        return PlanFailed((BindingError("INVALID_TIME_RANGE", "/time_range").error,))
    if (not window and ir.time_offsets) or len({o.name for o in ir.time_offsets}) != len(
        ir.time_offsets
    ):
        return PlanFailed((BindingError("INVALID_TIME_RANGE", "/time_offsets").error,))
    errors: list[PlanError] = []
    recipes: dict[str, MetricDef] = {}
    ratios = []
    for index, ref in enumerate(ir.metrics):
        try:
            definition, *components = _metric(resolver, ref, f"/metrics/{index}")
            for metric in components or [definition]:
                recipes.setdefault(metric.name, metric)
            if definition.numerator and definition.denominator:
                for offset, _ in periods:
                    ratio = (
                        _output_name(definition.name, offset),
                        _output_name(definition.numerator, offset),
                        _output_name(definition.denominator, offset),
                    )
                    if ratio not in ratios:
                        ratios.append(ratio)
        except BindingError as exc:
            errors.append(exc.error)
    grouped: dict[MetricBlock, tuple[Measure, ...]] = {}
    for metric in recipes.values():
        for offset, bounds in periods:
            try:
                block = _block(resolver, ir, metric, bounds, offset, "/metrics")
                key = replace(block, measures=())
                grouped[key] = (*grouped.get(key, ()), *block.measures)
            except BindingError as exc:
                errors.append(exc.error)
    if errors or not grouped:
        return PlanFailed(
            tuple(dict.fromkeys(errors)) or (BindingError("UNKNOWN_METRIC", "/metrics").error,)
        )
    blocks = tuple(
        replace(b, block_id=f"b{i}", measures=m) for i, (b, m) in enumerate(grouped.items(), 1)
    )
    columns = _columns(blocks, ratios, ir)
    if len({col.name.casefold() for col in columns}) != len(columns) or any(
        c.name.casefold() == "_t2s_rank" or not c.name or len(c.name) > 64 for c in columns
    ):
        errors.append(BindingError("UNKNOWN_REFERENCE", "/dimensions").error)
    names = {c.ref for c in columns} | {c.name for c in columns}
    dimensions = {d.id for d in ir.dimensions}
    for index, by in enumerate([x.by for x in ir.sort] + [x.by for x in ir.having]):
        if by not in names:
            errors.append(BindingError("UNKNOWN_REFERENCE", f"/sort_or_having/{index}").error)
    if ir.top_n:
        top = ir.top_n
        if (
            top.by not in names
            or not set(top.partition_by) <= dimensions
            or (top.scope == "PER_GROUP") != bool(top.partition_by)
        ):
            errors.append(BindingError("INVALID_TOP_N", "/top_n").error)
        resolver.note(Assumption(type="TOP_N_TIES", value="并列名次全部保留", source="top_n"))
    measure_names = {c.name for c in columns if c.kind != "WINDOW"} | {
        c.ref for c in columns if c.kind != "WINDOW"
    }
    for index, spec in enumerate(ir.window):
        if spec.func == "ROW_NUMBER" and ctx.bundle.db_version[:2] == (5, 7):
            errors.append(BindingError("UNSUPPORTED_ON_VERSION", f"/window/{index}").error)
        if (
            not spec.order_by
            or any(v.by not in measure_names for v in spec.order_by)
            or not set(spec.partition_by) <= dimensions
            or (spec.func == "CUMULATIVE_SUM" and spec.by not in measure_names)
        ):
            errors.append(BindingError("INVALID_WINDOW", f"/window/{index}").error)
        if spec.func == "CUMULATIVE_SUM":
            # The cumulative frame needs a unique position in each partition.
            # Grouped dimension keys are the uniqueness proof for both dialects.
            ordered = {item.by for item in spec.order_by}
            ordered.update(d.id for d in ir.dimensions if f"{d.id}_key" in ordered)
            if not dimensions <= set(spec.partition_by) | ordered:
                errors.append(BindingError("INVALID_WINDOW", f"/window/{index}").error)
    nested = None
    if ir.source:
        result = plan_query(ir.source.ir, ctx)
        if not isinstance(result, Planned):
            return result
        if ir.source.link_dimension not in dimensions or ir.source.link_dimension not in {
            d.id for d in result.ir.dimensions
        }:
            errors.append(BindingError("INVALID_NESTED_SOURCE", "/source").error)
        nested = result.plan
    if errors:
        return PlanFailed(tuple(errors))
    limit = ir.limit or resolver.model.defaults.default_limit
    if limit > ctx.max_limit:
        resolver.note(
            Assumption(type="LIMIT_CLAMPED", value=f"最多返回 {ctx.max_limit} 行", source="limit")
        )
    ir.limit = min(limit, ctx.max_limit)
    ir.assumptions = resolver.assumptions
    return Planned(
        ir,
        LogicalPlan(
            blocks,
            tuple((a, b, c) for a, b, c in ratios),
            tuple(ir.derived),
            tuple(ir.window),
            ir.top_n,
            tuple(ir.having),
            tuple(ir.sort),
            ir.limit,
            nested,
            ir.source.link_dimension if ir.source else None,
            columns,
            tuple(ir.assumptions),
        ),
    )
