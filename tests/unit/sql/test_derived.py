from decimal import Decimal

import pytest
from sqlglot import exp

from text2sql.sql.generator.derived import DerivedExpressionError, compile_derived


@pytest.mark.parametrize(
    "formula",
    [
        "SUM(count)",
        "a.b",
        "count; SELECT 1",
        "count ** 2",
        "count % 2",
        "1e5",
        "count@missing",
        "unknown + 1",
        "'count'",
        "count -- comment",
        "",
    ],
)
def test_only_documented_arithmetic_is_accepted(formula: str) -> None:
    with pytest.raises(DerivedExpressionError, match="INVALID_DERIVED_EXPR"):
        compile_derived(formula, {"count": exp.column("count", table="b")})


def test_ast_binding_and_safe_division() -> None:
    refs = {
        "count": exp.column("count", table="b"),
        "count@mom": exp.column("count__mom", table="b"),
    }
    tree = compile_derived("-(count - count@mom) / (2 + 0.5)", refs)
    assert isinstance(tree, exp.Div)
    assert tree.find(exp.Nullif) is not None
    assert {c.name for c in tree.find_all(exp.Column)} == {"count", "count__mom"}
    assert not refs["count"].parent
    assert tree.sql(dialect="mysql") == "-(b.count - b.count__mom) / NULLIF((2 + 0.5), 0)"
    assert {Decimal(v.this) for v in tree.find_all(exp.Literal)} == {
        Decimal(0),
        Decimal(2),
        Decimal("0.5"),
    }


def test_precedence_and_resource_bounds() -> None:
    result = compile_derived("1 + 2 * 3", {})
    assert isinstance(result, exp.Add) and isinstance(result.expression, exp.Mul)
    for text in ("(" * 200 + "1" + ")" * 200, "1+" * 5000 + "1"):
        with pytest.raises(DerivedExpressionError):
            compile_derived(text, {})
