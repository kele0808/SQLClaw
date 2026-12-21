"""Align grouped results before computing cross-block metrics."""

from dataclasses import replace

from text2sql.planner.logical_plan import LogicalPlan
from text2sql.sql.generator.blocks import dimension_names, ident


def compose(plan: LogicalPlan, sql: tuple[str, ...]) -> str:
    dims = plan.blocks[0].dimensions
    names = [ident(n) for d in dims for n in dimension_names(d)]
    keys = [ident(dimension_names(d)[0]) for d in dims]
    projected: list[str] = []
    joined = []
    if len(sql) == 1:
        source = f"({sql[0]}) AS b1"
        projected.extend(f"b1.{name}" for name in names)
    elif names and all(
        replace(b, block_id="", pre_aggregate=None, measures=())
        == replace(plan.blocks[0], block_id="", pre_aggregate=None, measures=())
        for b in plan.blocks
    ):
        # A left-joined pre-aggregation cannot change the set of dimension
        # groups. Reuse the first block as spine instead of scanning it twice.
        source = f"({sql[0]}) AS b1"
        projected.extend(f"b1.{name}" for name in names)
        for block, text in zip(plan.blocks[1:], sql[1:], strict=True):
            on = " AND ".join(f"b1.{key} <=> {block.block_id}.{key}" for key in keys)
            joined.append(f"LEFT JOIN ({text}) AS {block.block_id} ON {on}")
    elif names:
        fields = ", ".join(names)
        union = " UNION ".join(
            f"SELECT {fields} FROM ({text}) AS u{i}"  # noqa: S608
            for i, text in enumerate(sql)
        )
        source = f"({union}) AS s"
        projected.extend(f"s.{name}" for name in names)
        for b, text in zip(plan.blocks, sql, strict=True):
            on = " AND ".join(f"s.{key} <=> {b.block_id}.{key}" for key in keys)
            joined.append(f"LEFT JOIN ({text}) AS {b.block_id} ON {on}")
    else:
        source = f"({sql[0]}) AS b1"
        joined.extend(
            f"CROSS JOIN ({text}) AS {b.block_id}"
            for b, text in zip(plan.blocks[1:], sql[1:], strict=True)
        )
    for block in plan.blocks:
        for m in block.measures:
            field = f"{block.block_id}.{ident(m.output_name)}"
            # Missing groups in another period have zero count. A missing
            # sum or average remains NULL, distinct from a measured zero.
            if len(sql) > 1 and names and m.aggregation in ("count", "count_distinct"):
                field = f"COALESCE({field}, 0)"
            projected.append(f"{field} AS {ident(m.output_name)}")
    result = f"SELECT {', '.join(projected)} FROM {source}"  # noqa: S608
    if joined:
        result += " " + " ".join(joined)
    if plan.ratios:
        ratios = [
            f"r.{ident(num)} / NULLIF(r.{ident(den)}, 0) AS {ident(name)}"
            for name, num, den in plan.ratios
        ]
        result = f"SELECT r.*, {', '.join(ratios)} FROM ({result}) AS r"  # noqa: S608
    return result
