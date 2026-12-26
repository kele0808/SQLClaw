"""Render planner evidence without re-evaluating a relative date at display time."""

from collections.abc import Sequence
from datetime import time, timedelta

from text2sql.planner.context import MetricLineage
from text2sql.planner.query_ir import Assumption, QueryIR


def render_label(
    assumptions: Sequence[Assumption], ir: QueryIR | None, lineage: Sequence[MetricLineage]
) -> str:
    parts = []
    for item in lineage:
        if item.time_field:
            period = "不限时间"
            if item.time_window:
                # The planner resolves calendar ranges to [midnight, midnight).
                # A user reading an inclusive date range expects the last day.
                start, end = item.time_window
                if start.time() == end.time() == time.min:
                    period = f"{start.date()} 至 {end.date() - timedelta(days=1)}"
                else:
                    period = f"{start} 至 {end}（不含结束时刻）"
            parts.append(f"按 {item.time_field} 统计，{period}")
    for assumption in assumptions:
        if assumption.type == "DEFAULT_TIME_FIELD" and any(
            item.time_field == assumption.source for item in lineage
        ):
            continue
        parts.append(assumption.value)
    if ir is None or ir.plan_mode == "FALLBACK_SQL":
        if not any(a.type == "FALLBACK_SQL" for a in assumptions):
            parts.append("该查询未经结构化规划生成，口径未经认证")
    elif not parts:
        parts.append("按本次查询指定的口径统计")
    return "。".join(dict.fromkeys(parts)) + "。"
