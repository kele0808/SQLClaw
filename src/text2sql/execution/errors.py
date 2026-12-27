"""Safe diagnostics shared by validation and execution."""

import re
from typing import Literal

from text2sql.core.errors import AppError
from text2sql.metadata.snapshot import SchemaSnapshot

Stage = Literal["AST", "OBJECT", "SEMANTIC", "PERMISSION", "COST", "EXECUTION"]
ErrorCategory = Literal[
    # 校验
    "PARSE_ERROR",
    "MULTI_STATEMENT",
    "FORBIDDEN_STATEMENT",
    "LOCKING_READ",
    "SELECT_INTO",
    "FORBIDDEN_FUNCTION",
    "FORBIDDEN_SCHEMA",
    "LIMITS_EXCEEDED",
    "VERSION_UNSUPPORTED",
    "UNKNOWN_TABLE",
    "UNKNOWN_COLUMN",
    "STALE_OBJECT",
    "EDGE_NOT_VERIFIED",
    "CARTESIAN_PRODUCT",
    "FANOUT_UNSAFE",
    "PERMISSION_DENIED",
    "TABLE_ACCESS_REQUIRED",
    "COST_EXCEEDED",
    # 执行
    "TIMEOUT",
    "SYNTAX_ERROR",
    "DB_UNKNOWN_TABLE",
    "DB_UNKNOWN_COLUMN",
    "DB_PERMISSION_DENIED",
    "INVALID_GROUP_BY",
    "AMBIGUOUS_COLUMN",
    "TYPE_ERROR",
    "TOO_BUSY",
    "TENANT_NOT_CONFIGURED",
    "DB_UNAVAILABLE",
    "DB_ERROR",
]


_NON_RETRYABLE = frozenset(
    {
        "PERMISSION_DENIED",
        "TABLE_ACCESS_REQUIRED",
        "DB_PERMISSION_DENIED",
        "MULTI_STATEMENT",
        "LOCKING_READ",
        "SELECT_INTO",
        "VERSION_UNSUPPORTED",
        "STALE_OBJECT",
        "DB_UNKNOWN_TABLE",
        "DB_UNKNOWN_COLUMN",
        "COST_EXCEEDED",
        "TIMEOUT",
        "TOO_BUSY",
        "TENANT_NOT_CONFIGURED",
        "DB_UNAVAILABLE",
    }
)


class GatewayError(AppError):
    def __init__(self, category: ErrorCategory, stage: Stage, safe_detail: str):
        status = (
            403
            if category in {"TABLE_ACCESS_REQUIRED", "PERMISSION_DENIED", "DB_PERMISSION_DENIED"}
            else 422
        )
        if stage == "EXECUTION":
            status = (
                503 if category in {"DB_UNAVAILABLE", "TOO_BUSY", "TENANT_NOT_CONFIGURED"} else 502
            )
            if category == "TIMEOUT":
                status = 504
        message = (
            "缺少个人表权限，请通过 /api/v1/access/requests 申请"
            if category == "TABLE_ACCESS_REQUIRED"
            else f"查询失败（{category}）"
        )
        super().__init__(category, message, status)
        self.category = category
        self.stage = stage
        self.safe_detail = safe_detail
        self.retryable = category not in _NON_RETRYABLE and not category.startswith("FORBIDDEN_")


_MYSQL_ERRORS: dict[int, ErrorCategory] = {
    1064: "SYNTAX_ERROR",
    1054: "DB_UNKNOWN_COLUMN",
    1146: "DB_UNKNOWN_TABLE",
    1044: "DB_PERMISSION_DENIED",
    1142: "DB_PERMISSION_DENIED",
    1143: "DB_PERMISSION_DENIED",
    1345: "DB_PERMISSION_DENIED",
    3024: "TIMEOUT",
    1317: "TIMEOUT",
    1055: "INVALID_GROUP_BY",
    1052: "AMBIGUOUS_COLUMN",
    1264: "TYPE_ERROR",
    1292: "TYPE_ERROR",
    1366: "TYPE_ERROR",
    1040: "TOO_BUSY",
    2003: "DB_UNAVAILABLE",
    2006: "DB_UNAVAILABLE",
    2013: "DB_UNAVAILABLE",
}
_UNKNOWN_COLUMN = re.compile(r"^Unknown column '([A-Za-z_][A-Za-z0-9_.]*)' ")
_UNKNOWN_TABLE = re.compile(r"^Table '([A-Za-z_][A-Za-z0-9_.]*)' doesn't exist")


def classify_db_error(errno: int) -> ErrorCategory:
    return _MYSQL_ERRORS.get(errno, "DB_ERROR")


def sanitize_db_error(errno: int, message: str, snapshot: SchemaSnapshot) -> str:
    """Keep known identifiers only from driver fields that identify objects."""
    detail = f"{errno} {classify_db_error(errno)}"
    pattern = {1054: _UNKNOWN_COLUMN, 1146: _UNKNOWN_TABLE}.get(errno)
    match = pattern.match(message) if pattern else None
    if match is None:
        return detail
    name = match.group(1).split(".")[-1]
    if errno == 1146:
        table = snapshot.table(name)
        return f"{detail} {table.name}" if table else detail
    for table in snapshot.tables:
        if column := snapshot.column(table.name, name):
            return f"{detail} {column.name}"
    return detail
