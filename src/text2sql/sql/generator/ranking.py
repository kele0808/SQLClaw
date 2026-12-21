"""Render ranking with MySQL 8 windows or MySQL 5.7 scalar subqueries."""

from collections.abc import Sequence

from text2sql.planner.context import CompileContext
from text2sql.planner.logical_plan import LogicalPlan
from text2sql.planner.query_ir import OrderItem, WindowSpec
from text2sql.sql.generator.blocks import ident


def _preceding(order: Sequence[tuple[str, str]], *, inclusive: bool) -> str:
    terms = []
    prefix: list[str] = []
    for name, direction in order:
        left, right = f"rr.{name}", f"r.{name}"
        op = "<" if direction == "ASC" else ">"
        before = f"({left} {op} {right} OR ({left} IS NOT NULL AND {right} IS NULL))"
        terms.append("(" + " AND ".join([*prefix, before]) + ")")
        prefix.append(f"{left} <=> {right}")
    if inclusive:
        terms.append("(" + " AND ".join(prefix) + ")")
    return "(" + " OR ".join(terms) + ")"


def _window(spec: WindowSpec, source: str, plan: LogicalPlan, ctx: CompileContext) -> str:
    refs = {c.ref: ident(c.name) for c in plan.output_columns if c.kind != "DIMENSION_KEY"}
    refs.update({c.name: ident(c.name) for c in plan.output_columns})
    keys = {c.ref: ident(c.name) for c in plan.output_columns if c.kind == "DIMENSION_KEY"}
    parts = [keys.get(name, refs[name]) for name in spec.partition_by]
    order = [
        (keys.get(o.by, refs[o.by]) if spec.func == "CUMULATIVE_SUM" else refs[o.by], o.order)
        for o in spec.order_by
    ]
    by = refs[spec.by] if spec.by else ""
    if ctx.bundle.db_version[:2] == (8, 0):
        partition = ("PARTITION BY " + ", ".join(f"r.{p}" for p in parts) + " ") if parts else ""
        orders = ", ".join(f"r.{name} IS NULL, r.{name} {direction}" for name, direction in order)
        if spec.func == "CUMULATIVE_SUM":
            return f"SUM(r.{by}) OVER ({partition}ORDER BY {orders} ROWS UNBOUNDED PRECEDING)"
        return f"{spec.func}() OVER ({partition}ORDER BY {orders})"
    conditions = [f"rr.{p} <=> r.{p}" for p in parts]
    conditions.append(_preceding(order, inclusive=spec.func == "CUMULATIVE_SUM"))
    if spec.func == "CUMULATIVE_SUM":
        aggregate = f"SUM(rr.{by})"
        prefix = ""
    elif spec.func == "DENSE_RANK":
        # MySQL COUNT(DISTINCT tuple) drops rows with NULL. A grouped
        # derived table represents the distinct order keys explicitly.
        group = ", ".join(dict.fromkeys([*parts, *(name for name, _ in order)]))
        source = f"SELECT {group} FROM ({source}) AS g GROUP BY {group}"  # noqa: S608
        aggregate = "COUNT(*)"
        prefix = "1 + "
    else:
        aggregate = "COUNT(*)"
        prefix = "1 + "
    return f"{prefix}(SELECT {aggregate} FROM ({source}) AS rr WHERE {' AND '.join(conditions)})"  # noqa: S608


def rank(source: str, plan: LogicalPlan, ctx: CompileContext) -> str:
    if plan.windows:
        projections = ", ".join(
            f"{_window(w, source, plan, ctx)} AS {ident(w.name)}" for w in plan.windows
        )
        source = f"SELECT r.*, {projections} FROM ({source}) AS r"  # noqa: S608
    if top := plan.top_n:
        key = next(c.name for c in plan.output_columns if c.ref == top.by or c.name == top.by)
        source = f"SELECT n.* FROM ({source}) AS n WHERE n.{ident(key)} IS NOT NULL"  # noqa: S608
        window = WindowSpec(
            name="_t2s_rank",
            func="RANK",
            partition_by=top.partition_by,
            order_by=[OrderItem(by=top.by, order=top.order)],
        )
        ranking = _window(window, source, plan, ctx)
        source = f"SELECT r.*, {ranking} AS `_t2s_rank` FROM ({source}) AS r"  # noqa: S608
        source = f"SELECT k.* FROM ({source}) AS k WHERE k.`_t2s_rank` <= {top.n}"  # noqa: S608
    return source
