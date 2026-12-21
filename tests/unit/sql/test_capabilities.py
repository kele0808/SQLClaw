from sqlglot import parse_one

from text2sql.sql.dialect.capabilities import capabilities_for, capability_violations


def test_nested_ast_and_version_boundaries() -> None:
    old = capabilities_for((5, 7, 44))
    modern = capabilities_for((8, 0, 18))
    assert old.max_execution_time and not old.explain_analyze
    assert not capabilities_for((8, 0, 17)).explain_analyze and modern.explain_analyze
    tree = parse_one("WITH a AS (SELECT 1) SELECT RANK() OVER (ORDER BY 1) FROM a", read="mysql")
    assert capability_violations(tree, old) == ["CTE", "WINDOW_FUNCTION"]
    assert not capability_violations(tree, modern)
    assert not capability_violations(parse_one("SELECT 'WITH rank() over()'"), old)
