"""Apply the outer result budget after all other validation completes."""

from sqlglot import exp

from text2sql.execution.errors import GatewayError


def bound_result(tree: exp.Query, max_rows: int) -> exp.Query:
    """Reserve one row to detect truncation, preserving smaller user limits."""
    if max_rows < 1:
        raise ValueError("max_rows must be positive")
    query = tree.copy()
    limit = query.args.get("limit")
    if limit:
        value = limit.expression
        if not isinstance(value, exp.Literal) or not value.is_int or int(value.this) < 0:
            raise GatewayError("LIMITS_EXCEEDED", "AST", "LIMIT requires a nonnegative integer")
        if int(value.this) <= max_rows:
            return query
    query.set("limit", None)
    if isinstance(query, exp.Union):
        offset = query.args.get("offset")
        query.set("offset", None)
        query = exp.select("*").from_(query.subquery("_q"))
        if offset is not None:
            query.set("offset", offset)
    query.set("limit", exp.Limit(expression=exp.Literal.number(max_rows + 1)))
    return query
