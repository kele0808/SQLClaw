import pytest

from text2sql.core.config import get_settings
from text2sql.execution.errors import GatewayError
from text2sql.execution.explain import check_cost, parse_explain


def test_query_blocks_do_not_multiply_each_other() -> None:
    nested = {
        "query_block": {
            "nested_loop": [
                {"table": {"table_name": "a", "access_type": "ALL", "rows_examined_per_scan": 200}},
                {
                    "table": {
                        "table_name": "b",
                        "rows_examined_per_scan": 30,
                        "materialized_from_subquery": {
                            "query_block": {
                                "table": {"table_name": "c", "rows_examined_per_scan": 1000}
                            }
                        },
                    }
                },
            ],
            "using_filesort": True,
        }
    }
    summary = parse_explain(nested)
    assert summary.max_rows_product == 6000
    assert summary.full_scans == (("a", 200),)
    assert summary.using_filesort
    settings = get_settings()
    settings.cost_full_scan_rows = 100
    with pytest.raises(GatewayError, match="COST_EXCEEDED"):
        check_cost(summary, settings)
    settings.cost_full_scan_rows = 1000
    assert check_cost(summary, settings)


@pytest.mark.parametrize("rows", [-1, True, "unknown", float("inf")])
def test_invalid_estimates_fail_closed(rows: object) -> None:
    with pytest.raises(GatewayError):
        parse_explain(
            {"query_block": {"table": {"table_name": "x", "rows_examined_per_scan": rows}}}
        )
