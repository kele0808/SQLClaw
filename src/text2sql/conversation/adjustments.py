"""Offer only individual edits that still plan against the visible catalog."""

from pydantic import BaseModel

from text2sql.planner.context import CompileContext, Planned
from text2sql.planner.ir_edit import IREditOp, SetJoinRole, SetTimeField, SetTimeRange, apply_edits
from text2sql.planner.planner import plan_query
from text2sql.planner.query_ir import QueryIR, TimeRange


class Adjustment(BaseModel):
    label: str
    edits: list[IREditOp]


def suggest(planned_ir: QueryIR, ctx: CompileContext) -> list[Adjustment]:
    model = ctx.bundle.semantic
    items: list[Adjustment] = []
    # Ad hoc ratios use component names, not a registered metric ID.
    anchors = {
        model.anchor_table(name)
        for ref in planned_ir.metrics
        for name in ((ref,) if isinstance(ref, str) else (ref.numerator, ref.denominator))
    }

    def offer(label: str, edit: IREditOp) -> None:
        # Changing one path can invalidate another dimension through fan-out.
        if isinstance(plan_query(apply_edits(planned_ir, [edit]), ctx), Planned):
            items.append(Adjustment(label=label, edits=[edit]))

    for note in planned_ir.assumptions:
        if note.type == "DEFAULT_TIME_RANGE":
            for label, period in (
                ("最近 7 天", TimeRange(type="RELATIVE", unit="DAY", value=7)),
                ("最近 90 天", TimeRange(type="RELATIVE", unit="DAY", value=90)),
                ("今年至今", TimeRange(type="CALENDAR_TO_DATE", unit="YEAR")),
            ):
                if planned_ir.time_range:
                    period.time_field = planned_ir.time_range.time_field
                offer(label, SetTimeRange(op="set_time_range", time_range=period))
        elif note.type == "DEFAULT_JOIN_ROLE":
            for anchor in sorted(anchors):
                for path in model.join_paths(note.source, anchor):
                    if not path.default and not any(
                        ctx.stale.is_stale("EDGE", e) for e in path.edges
                    ):
                        offer(
                            "改为" + path.label,
                            SetJoinRole(
                                op="set_join_role", dimension=note.source, join_role=path.role
                            ),
                        )
        elif note.type == "DEFAULT_TIME_FIELD":
            table = ctx.bundle.snapshot.table(note.source.partition(".")[0])
            if table is None or table.name not in anchors:
                continue
            for column in table.columns:
                key = f"{table.name}.{column.name}"
                annotation = model.column(key)
                if (
                    column.data_type.lower() not in {"date", "datetime", "timestamp"}
                    or key == note.source
                    or annotation.private
                    or annotation.deprecated
                    or ctx.stale.column_or_table_stale(key)
                ):
                    continue
                label = column.name if column.comment_flags else column.comment or column.name
                offer(f"改为按{label}统计", SetTimeField(op="set_time_field", time_field=key))
    return items
