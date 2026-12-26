from dataclasses import replace
from datetime import datetime
from decimal import Decimal

import pytest

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.core.errors import AppError
from text2sql.execution.explain import ExplainSummary
from text2sql.execution.gateway import ExecutionResult, ResultColumn
from text2sql.planner.context import CompiledQuery, MetricLineage, OutputColumn
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle

RATE = "work_order_completion_rate"
IR = QueryIR(metrics=[RATE])
QUERY = CompiledQuery(
    "SELECT ...",
    "mysql",
    (8, 0, 46),
    frozenset(),
    (),
    (
        OutputColumn("customer_key", "DIMENSION_KEY", "customer"),
        OutputColumn("customer", "DIMENSION_LABEL", "customer"),
        OutputColumn("prior", "OFFSET_METRIC", RATE + "@prior"),
    ),
    (
        MetricLineage(
            "prior",
            ("t_work_order",),
            (),
            "COUNT(*)",
            (),
            "t_work_order.create_time",
            (datetime(2026, 6, 1), datetime(2026, 7, 1)),
            1,
        ),
    ),
    (),
)


def result(*rows: tuple[object, ...]) -> ExecutionResult:
    return ExecutionResult(
        tuple(ResultColumn(c.name, False) for c in QUERY.output_columns),
        rows,
        len(rows),
        False,
        5,
        "SELECT ...",
        ExplainSummary((), 1, False, False),
        (),
        1,
    )


def test_check_contract_before_empty_result(bundle: ReleaseBundle) -> None:
    from text2sql.execution.result_validator import validate_result

    with pytest.raises(AppError) as exc:
        validate_result(replace(result(), columns=result().columns[::-1]), QUERY, IR, bundle)
    assert exc.value.code == "INTERNAL_ERROR"
    warnings = validate_result(result(), QUERY, IR, bundle)
    assert "EMPTY_RESULT" in str(warnings) and "ALL_NULL_COLUMN" not in str(warnings)


def test_group_identity_bounds_null_and_truncation(bundle: ReleaseBundle) -> None:
    from text2sql.execution.result_validator import validate_result

    valid = result((1, "same", Decimal("1.0")), (2, "same", 0))
    warnings = str(validate_result(valid, QUERY, IR, bundle))
    assert "DUPLICATE_GROUP" not in warnings and "RATIO_OUT_OF_RANGE" not in warnings
    bad = result((1, "same", None), (1, "changed", Decimal("1.000000000000000001")))
    warnings = str(validate_result(replace(bad, truncated=True), QUERY, IR, bundle))
    assert all(code in warnings for code in ["DUPLICATE_GROUP", "TRUNCATED", "RATIO_OUT_OF_RANGE"])
    assert "ALL_NULL_COLUMN" in str(validate_result(result((1, "name", None)), QUERY, IR, bundle))


def test_fallback_lineage_uses_physical_sources(bundle: ReleaseBundle) -> None:
    from text2sql.agent.lineage import fallback_lineage

    sql = """WITH unused AS (SELECT id FROM t_employee), w AS (SELECT id FROM t_work_order)
        SELECT COUNT(*) AS n FROM w"""
    (count,) = fallback_lineage(sql, bundle)
    assert count.source_tables == ("t_work_order",) and count.source_columns == ()
    assert count.aggregation == "COUNT(*)" and count.metadata_release_id == bundle.release_id
    (item,) = fallback_lineage(
        "SELECT q.n FROM (SELECT MAX(w.id) AS n FROM t_work_order w) q", bundle
    )
    assert item.source_columns == ("t_work_order.id",) and "MAX(" in item.aggregation
    (both,) = fallback_lineage(
        "SELECT id FROM t_employee UNION ALL SELECT id FROM t_work_order", bundle
    )
    assert both.source_columns == ("t_employee.id", "t_work_order.id")


def test_report_uses_actual_interval_and_no_row_text(bundle: ReleaseBundle) -> None:
    from text2sql.agent.results import describe_result

    report = describe_result(result((1, "secret", 1)), QUERY, IR, bundle)
    assert report.lineage == QUERY.lineage
    assert all(x in report.label for x in ["create_time", "2026-06-01", "2026-06-30"])
    assert "工单完成率" in report.explanation and "1 行" in report.explanation
    assert "secret" not in str(report)


def test_opt_in_explanation_excludes_masked_and_dimension_values(
    bundle: ReleaseBundle, monkeypatch: pytest.MonkeyPatch
) -> None:
    from text2sql.agent.results import describe_result
    from text2sql.core.config import get_settings
    from text2sql.llm.providers.fake import FakeLLM

    provider = FakeLLM({"explain": ['{"explanation":"两行"}']})
    data = result((1, "secret", 45678), (2, "hidden", 321))
    data = replace(data, columns=(*data.columns[:2], ResultColumn("prior", True)))
    describe_result(data, QUERY, IR, bundle, provider=provider)
    assert not provider.requests
    monkeypatch.setattr(get_settings(), "llm_explain_results", True)
    report = describe_result(data, QUERY, IR, bundle, provider=provider)
    assert "两行" in report.explanation
    assert all(x not in str(provider.requests) for x in ("secret", "hidden", "45678", "SELECT ..."))


def test_fallback_group_and_no_time_claim(bundle: ReleaseBundle) -> None:
    from text2sql.agent.results import describe_result

    data = replace(
        result((1, "a", 1), (1, "a", 2)),
        executed_sql="SELECT id AS customer_key, id AS customer, COUNT(*) AS prior "
        "FROM t_work_order GROUP BY id",
    )
    ir = QueryIR.model_validate(
        {"metrics": [], "dimensions": ["customer"], "plan_mode": "FALLBACK_SQL"}
    )
    report = describe_result(data, None, ir, bundle)
    assert "DUPLICATE_GROUP" in str(report.warnings)
    assert "未经认证" in report.label and "不限时间" not in report.label


def test_mark_draft_and_keep_distinct_windows(bundle: ReleaseBundle) -> None:
    from text2sql.agent.results import describe_result
    from text2sql.planner.query_ir import Assumption

    draft = Assumption(type="METRIC_STATUS", value="口径未经业务确认", source=RATE)
    default = Assumption(type="DEFAULT_FILTER", value="已应用默认过滤", source="t_work_order")
    all_time = replace(QUERY.lineage[0], time_window=None)
    query = replace(
        QUERY, assumptions=(draft, default), lineage=(*QUERY.lineage, all_time, all_time)
    )
    report = describe_result(result(), query, IR, bundle)
    assert "DRAFT_DEFINITION" in str(report.warnings)
    assert report.label.count("不限时间") == 1
    assert "2026-06-30" in report.label and "已应用默认过滤" in report.label


def test_subday_window_preserves_exclusive_end() -> None:
    from text2sql.clarify.assumptions import render_label

    item = replace(
        QUERY.lineage[0], time_window=(datetime(2026, 6, 2, 8), datetime(2026, 6, 2, 11))
    )
    label = render_label((), IR, (item,))
    assert "08:00" in label and "11:00" in label and "不含" in label


@pytest.mark.parametrize("kind", ["DERIVED", "WINDOW"])
def test_numeric_calculations_have_only_summary_statistics(kind: str) -> None:
    import json
    from typing import Literal, cast

    from text2sql.agent.results import _summary

    col = OutputColumn("prior", cast(Literal["DERIVED", "WINDOW"], kind), "prior")
    query = replace(QUERY, output_columns=(*QUERY.output_columns[:2], col))
    data = json.loads(_summary(result((443, "x", 2), (444, "y", 3)), query))
    assert data["metrics"] == {"prior": {"min": "2", "max": "3", "sum": "5"}}


def test_template_discloses_empty_and_truncated_results(bundle: ReleaseBundle) -> None:
    from text2sql.agent.results import describe_result

    empty = describe_result(result(), QUERY, IR, bundle)
    assert "没有符合条件的数据" in empty.explanation
    limited = describe_result(replace(result((1, "a", 1)), truncated=True), QUERY, IR, bundle)
    assert "截断" in limited.explanation and "前 1 行" in limited.explanation
