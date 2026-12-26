"""Build the understanding context from reviewed definitions, never raw DDL."""

import json

from text2sql.planner.context import CompileContext
from text2sql.retrieval.keyword import RetrievalResult, semantic_available


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _public_columns(ctx: CompileContext) -> set[str]:
    model = ctx.bundle.semantic
    keys = set()
    for table in ctx.bundle.snapshot.tables:
        for column in table.columns:
            key = f"{table.name}.{column.name}"
            annotation = model.column(key)
            if not (
                annotation.private or annotation.deprecated or ctx.stale.column_or_table_stale(key)
            ):
                keys.add(key)
    return keys


def public_defaults(ctx: CompileContext, tables: set[str], columns: set[str] | None = None) -> str:
    """Scope default rules just as strictly as the schema summary."""
    if columns is None:
        columns = _public_columns(ctx)
    defaults = ctx.bundle.semantic.defaults
    safe_filters = {
        table: tuple(
            f
            for f in filters
            if (f.table or table) in tables and f"{f.table or table}.{f.column}" in columns
        )
        for table, filters in defaults.default_filters.items()
        if table in tables
    }
    defaults = defaults.model_copy(update={"default_filters": safe_filters})
    return defaults.model_dump_json()


def understanding_sections(
    ctx: CompileContext, result: RetrievalResult, index: int
) -> dict[str, str]:
    """Recheck live dependencies before inserting examples or index hits.

    Candidate numbers are zero-based. The first uses every recalled example.
    Each subsequent candidate omits one example without changing shared state.
    """
    model = ctx.bundle.semantic
    columns = _public_columns(ctx)
    metrics = [
        m for m in model.metrics() if semantic_available(model, ctx.stale, ("METRIC", m.name))
    ]
    dimensions = [
        d for d in model.dimensions() if semantic_available(model, ctx.stale, ("DIMENSION", d.name))
    ]
    small = len(metrics) + len(dimensions) <= 60
    metric_data = {
        m.name: {
            "label": m.display_name,
            "description": m.description,
            "matched": m.name in result.metrics,
        }
        for m in metrics
        if small or m.name in result.metrics
    }
    dimension_data = {
        d.name: {
            "label": d.display_name,
            "matched": d.name in result.dimensions,
            "roles": [
                {"role": path.role, "label": path.label, "default": path.default}
                for path in d.join_paths
                if not any(ctx.stale.is_stale("EDGE", edge) for edge in path.edges)
            ],
        }
        for d in dimensions
        if small or d.name in result.dimensions
    }
    enums = {}
    enum_refs: set[str] = set()
    for key in sorted(columns):
        enum = model.enum(key)
        if enum and enum.status != "DEPRECATED" and not ctx.stale.is_stale("ENUM", key):
            enums[key] = [value.model_dump() for value in enum.values]
            enum_refs.update(f"{key}={v.code}" for v in enum.values)
    allowed = {
        "metric": set(metric_data),
        "dimension": set(dimension_data),
        "enum_value": enum_refs,
        "table": {
            t.name for t in ctx.bundle.snapshot.tables if not ctx.stale.is_stale("TABLE", t.name)
        },
    }
    # Do not turn a multi-option term into an implicit default by silently
    # dropping one unavailable option.
    terms = [
        term.model_dump()
        for term in model.terms()
        if all(c.ref in allowed[c.kind] for c in term.candidates)
    ]
    sections = {
        "as_of": ctx.as_of.isoformat(),
        "catalog": _json(
            {"metrics": metric_data, "dimensions": dimension_data, "terms": terms, "enums": enums}
        ),
        "defaults": public_defaults(ctx, allowed["table"], columns),
    }
    examples = {e.id: e for e in model.examples(ctx.stale)}
    selected = [
        {"question": examples[key].question, "ir": examples[key].ir}
        for i, key in enumerate(result.examples)
        if i != index - 1 and key in examples
    ]
    if selected:
        sections["examples"] = _json(selected)
    hits = [
        {"column": h.column_key, "value": h.value}
        for h in result.value_hits
        if h.column_key in columns and model.column(h.column_key).value_index is not False
    ]
    if hits:
        sections["value_hits"] = "候选，未经确认 " + _json(hits[:10])
    return sections
