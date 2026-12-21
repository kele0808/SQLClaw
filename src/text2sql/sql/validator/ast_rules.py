"""Validate the read-only MySQL syntax and resource bounds in Spec 07 §4.3."""

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from text2sql.execution.errors import GatewayError
from text2sql.sql.dialect.capabilities import capabilities_for, capability_violations

_ALLOWED = frozenset(
    {
        "COUNT",
        "SUM",
        "AVG",
        "MIN",
        "MAX",
        "GROUP_CONCAT",
        "RANK",
        "DENSE_RANK",
        "ROW_NUMBER",
        "IF",
        "IFNULL",
        "COALESCE",
        "NULLIF",
        "CASE",
        "GREATEST",
        "LEAST",
        "CAST",
        "CONVERT",
        "ROUND",
        "FLOOR",
        "CEIL",
        "ABS",
        "MOD",
        "CONCAT",
        "CONCAT_WS",
        "SUBSTRING",
        "LEFT",
        "RIGHT",
        "UPPER",
        "LOWER",
        "TRIM",
        "LENGTH",
        "CHAR_LENGTH",
        "REPLACE",
        "DATE",
        "DATE_FORMAT",
        "YEAR",
        "QUARTER",
        "MONTH",
        "WEEK",
        "YEARWEEK",
        "DAY",
        "DAYOFWEEK",
        "HOUR",
        "DATE_ADD",
        "DATE_SUB",
        "DATEDIFF",
        "TIMESTAMPDIFF",
        "STR_TO_DATE",
        "CURRENT_DATE",
        "CURDATE",
        "NOW",
        "CURRENT_TIMESTAMP",
        "LAST_DAY",
        "TIME_TO_STR",
        "TS_OR_DS_TO_TIMESTAMP",
        "TS_OR_DS_TO_DATE",
        "AND",
        "OR",
    }
)
_SYSTEM_SCHEMAS = frozenset({"information_schema", "mysql", "performance_schema", "sys"})
_DANGEROUS = frozenset(
    {
        "SLEEP",
        "BENCHMARK",
        "LOAD_FILE",
        "GET_LOCK",
        "RELEASE_LOCK",
        "DATABASE",
        "USER",
        "CURRENT_USER",
        "VERSION",
        "CONNECTION_ID",
    }
)


@dataclass(frozen=True)
class AstLimits:
    max_sql_length: int = 20_000
    max_join_tables: int = 10
    max_subquery_depth: int = 5


def _check_nodes(tree: exp.Query) -> None:
    for node in tree.walk():
        if isinstance(node, (exp.DML, exp.DDL, exp.Command, exp.Hint)):
            raise GatewayError(
                "FORBIDDEN_STATEMENT", "AST", "only plain read-only queries are allowed"
            )
        if isinstance(node, exp.Select):
            if node.args.get("locks"):
                raise GatewayError("LOCKING_READ", "AST", "locking clause is forbidden")
            if node.args.get("into"):
                raise GatewayError("SELECT_INTO", "AST", "SELECT INTO is forbidden")
        if isinstance(node, (exp.Parameter, exp.SessionParameter, exp.PropertyEQ, exp.Placeholder)):
            raise GatewayError(
                "FORBIDDEN_FUNCTION", "AST", "variables and assignments are forbidden"
            )
        if isinstance(node, exp.Func):
            name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).upper()
            if (
                name not in _ALLOWED
                or isinstance(node, exp.Anonymous)
                and name not in {"NOW", "YEARWEEK"}
            ):
                detail = (
                    f"forbidden function {name}"
                    if name in _DANGEROUS
                    else "function is outside the allowlist"
                )
                raise GatewayError("FORBIDDEN_FUNCTION", "AST", detail)
        if isinstance(node, (exp.Column, exp.Table)) and (
            node.db
            or node.catalog
            or isinstance(node, exp.Table)
            and node.name.lower() in _SYSTEM_SCHEMAS
        ):
            raise GatewayError(
                "FORBIDDEN_SCHEMA", "AST", "database-qualified objects are forbidden"
            )


def _check_limits(tree: exp.Query, limits: AstLimits) -> None:
    tables = sum(1 for _ in tree.find_all(exp.Table))
    if tables > limits.max_join_tables:
        raise GatewayError("LIMITS_EXCEEDED", "AST", "too many table references")
    pending: list[tuple[exp.Expr, int]] = [(tree, 0)]
    while pending:
        node, depth = pending.pop()
        if depth > limits.max_subquery_depth:
            raise GatewayError("LIMITS_EXCEEDED", "AST", "subquery nesting too deep")
        pending.extend(
            (child, depth + int(isinstance(child, (exp.Subquery, exp.CTE))))
            for child in node.iter_expressions()
        )


def parse_query(sql: str, version: tuple[int, int, int], limits: AstLimits) -> exp.Query:
    if len(sql) > limits.max_sql_length:
        raise GatewayError("PARSE_ERROR", "AST", "query length exceeds configured limit")
    # The server can execute contents of version comments. Reject them before
    # trusting the parsed AST, including the MariaDB variant.
    if "/*!" in sql or "/*M!" in sql.upper():
        raise GatewayError("FORBIDDEN_STATEMENT", "AST", "executable comments are forbidden")
    try:
        statements = sqlglot.parse(sql, read="mysql")
    except (SqlglotError, RecursionError):
        raise GatewayError("PARSE_ERROR", "AST", "invalid MySQL syntax") from None
    if not statements or statements == [None]:
        raise GatewayError("PARSE_ERROR", "AST", "missing SQL query")
    if len(statements) != 1:
        raise GatewayError("MULTI_STATEMENT", "AST", "exactly one statement is required")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union)):
        raise GatewayError("FORBIDDEN_STATEMENT", "AST", "only SELECT and UNION are allowed")
    _check_nodes(tree)
    _check_limits(tree, limits)
    if violations := capability_violations(tree, capabilities_for(version)):
        raise GatewayError("VERSION_UNSUPPORTED", "AST", ", ".join(violations))
    return tree
