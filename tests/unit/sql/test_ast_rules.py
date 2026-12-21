import pytest

from text2sql.execution.errors import GatewayError
from text2sql.sql.validator.ast_rules import AstLimits, parse_query


@pytest.mark.parametrize(
    ("sql", "category"),
    [
        ("", "PARSE_ERROR"),
        ("SELECT 1; SELECT 2", "MULTI_STATEMENT"),
        ("CREATE TABLE scratch (id INT)", "FORBIDDEN_STATEMENT"),
        ("SELECT sample_function(1)", "FORBIDDEN_FUNCTION"),
        ("SELECT id FROM local_data.t_order", "FORBIDDEN_SCHEMA"),
        ("SELECT id FROM t_order FOR UPDATE", "LOCKING_READ"),
        ("SELECT ROW_NUMBER() OVER (ORDER BY id) FROM t_order", "VERSION_UNSUPPORTED"),
    ],
)
def test_ast_policy_rejects_disallowed_queries(sql: str, category: str) -> None:
    with pytest.raises(GatewayError) as err:
        parse_query(sql, (5, 7, 44), AstLimits())
    assert err.value.category == category and err.value.stage == "AST"


def test_ast_allows_aggregation_and_applies_limits() -> None:
    query = "SELECT COUNT(id) FROM t_order"
    assert parse_query(query, (5, 7, 44), AstLimits()).sql(dialect="mysql") == query
    with pytest.raises(GatewayError, match="LIMITS_EXCEEDED"):
        parse_query(
            "SELECT * FROM (SELECT * FROM (SELECT id FROM t_order) a) b",
            (8, 0, 46),
            AstLimits(max_subquery_depth=1),
        )
    with pytest.raises(GatewayError, match="LIMITS_EXCEEDED"):
        parse_query(
            "SELECT * FROM t_order UNION SELECT * FROM t_customer",
            (8, 0, 46),
            AstLimits(max_join_tables=1),
        )


def test_compiler_snapshots_pass_default_ast_bounds() -> None:
    from pathlib import Path

    snapshots = Path(__file__).parent / "snapshots"
    files = sorted(snapshots.glob("*.sql"))
    assert files
    for path in files:
        target = (5, 7, 44) if "mysql57" in path.name else (8, 0, 46)
        parse_query(path.read_text(), target, AstLimits())


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT id FROM t_order", "SELECT id FROM t_order LIMIT 3"),
        ("SELECT id FROM t_order LIMIT 1", "SELECT id FROM t_order LIMIT 1"),
        (
            "SELECT id FROM t_order UNION SELECT id FROM t_customer LIMIT 100",
            "SELECT * FROM (SELECT id FROM t_order UNION SELECT id FROM t_customer) AS _q LIMIT 3",
        ),
    ],
)
def test_outer_bound_keeps_source_ast(sql: str, expected: str) -> None:
    from text2sql.sql.validator.rewrite import bound_result

    tree = parse_query(sql, (8, 0, 46), AstLimits())
    original = tree.sql(dialect="mysql")
    assert bound_result(tree, 2).sql(dialect="mysql") == expected
    assert tree.sql(dialect="mysql") == original
