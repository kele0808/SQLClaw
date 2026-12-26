"""Check the audited, masked result without issuing additional queries."""

from decimal import Decimal

from text2sql.core.errors import INTERNAL_ERROR, AppError
from text2sql.execution.gateway import ExecutionResult
from text2sql.planner.context import CompiledQuery, OutputColumn
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle


def _columns(
    result: ExecutionResult, compiled: CompiledQuery | None, ir: QueryIR | None
) -> dict[int, OutputColumn]:
    names = tuple(c.name for c in result.columns)
    if compiled:
        if names != tuple(c.name for c in compiled.output_columns):
            raise AppError(INTERNAL_ERROR, "COLUMN_MISMATCH 返回列与编译结果不一致", 500)
        return dict(enumerate(compiled.output_columns))
    # SQL aliases alone do not establish semantic identity. Require a matching
    # reference from the original question before checking a fallback group.
    if ir is None:
        return {}
    refs = {m if isinstance(m, str) else m.id for m in ir.metrics}
    known = {name: OutputColumn(name, "METRIC", name) for name in refs}
    for dim in ir.dimensions:
        known[dim.id] = OutputColumn(dim.id, "DIMENSION_LABEL", dim.id)
        key = dim.id + "_key"
        known[key] = OutputColumn(key, "DIMENSION_KEY", dim.id)
    return {i: known[name] for i, name in enumerate(names) if name in known}


def validate_result(
    result: ExecutionResult,
    compiled: CompiledQuery | None,
    ir: QueryIR | None,
    bundle: ReleaseBundle,
) -> tuple[str, ...]:
    columns = _columns(result, compiled, ir)
    metrics = {m.name: m for m in bundle.semantic.metrics()}
    dimensions = {d.name: d for d in bundle.semantic.dimensions()}
    groups: dict[str, int] = {}
    warnings: list[str] = []
    draft = bool(
        compiled
        and any(a.type in {"DEFINITION_STATUS", "METRIC_STATUS"} for a in compiled.assumptions)
    )
    if not result.rows:
        warnings.append("EMPTY_RESULT 没有符合条件的数据，请检查时间范围与过滤条件")
    for i, column in columns.items():
        ref = column.ref.partition("@")[0]
        if column.kind in {"DIMENSION_KEY", "DIMENSION_LABEL"}:
            if ref in dimensions and dimensions[ref].status != "VERIFIED":
                draft = True
            # Distinct customers may share the same label. A masked identifier
            # also collapses different groups, so never compare masked keys.
            if column.kind == "DIMENSION_KEY" or ref not in groups:
                groups[ref] = i
            continue
        if column.kind not in {"METRIC", "OFFSET_METRIC"}:
            continue
        metric = metrics.get(ref)
        if metric and metric.status != "VERIFIED":
            draft = True
        if not result.rows or result.columns[i].masked:
            continue
        values = [row[i] for row in result.rows if row[i] is not None]
        if not values:
            warnings.append(f"ALL_NULL_COLUMN 指标 {column.name} 在该范围内没有可计算的数据")
        elif metric and metric.value_range:
            lo, hi = metric.value_range
            # Preserve MySQL DECIMAL precision even immediately above 1.
            for value in values:
                if not isinstance(value, (Decimal, int, float)):
                    continue
                if (lo is not None and value < Decimal(str(lo))) or (
                    hi is not None and value > Decimal(str(hi))
                ):
                    warnings.append(
                        f"RATIO_OUT_OF_RANGE {column.name} 超出定义范围 {metric.value_range}"
                    )
                    break
    if groups and not any(result.columns[i].masked for i in groups.values()):
        keys = {tuple(row[i] for i in groups.values()) for row in result.rows}
        if len(keys) < len(result.rows):
            warnings.append("DUPLICATE_GROUP 结果中存在重复分组，可能有重复计数")
    if result.truncated:
        warnings.append(f"TRUNCATED 结果已截断，只显示前 {result.row_count} 行")
    if draft:
        warnings.append("DRAFT_DEFINITION 口径未经业务确认")
    return tuple(warnings)
