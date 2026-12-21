"""Interpret MySQL JSON plans without executing business queries."""

import json
from dataclasses import dataclass
from typing import Any

from text2sql.core.config import Settings
from text2sql.execution.errors import GatewayError


@dataclass(frozen=True)
class ExplainSummary:
    full_scans: tuple[tuple[str, int], ...]
    max_rows_product: int
    using_filesort: bool
    using_temporary: bool


def parse_explain(plan: dict[str, Any] | str) -> ExplainSummary:
    """Extract conservative scan estimates from MySQL 5.7/8.0 JSON plans.

    Each nested_loop belongs to its own query block. Materialized subqueries
    contribute their own maxima, rather than multiplying independent blocks.
    Malformed or missing table estimates reject the plan instead of making a
    failed parse look like a cheap query. Constant plans may have no table.
    """
    try:
        document = json.loads(plan) if isinstance(plan, str) else plan
        if not isinstance(document, dict) or not isinstance(document.get("query_block"), dict):
            raise ValueError
        scans = []
        products = []
        flags = {"using_filesort": False, "using_temporary_table": False}
        pending = [document]
        seen = 0
        while pending:
            node = pending.pop()
            seen += 1
            if seen > 10000:
                raise ValueError
            if not isinstance(node, dict):
                continue
            for flag in flags:
                flags[flag] |= node.get(flag) is True
            if "table" in node:
                table = node["table"]
                if not isinstance(table, dict):
                    raise ValueError
                rows = _rows(table)
                products.append(rows)
                if table.get("access_type") == "ALL":
                    name = table.get("table_name")
                    if not isinstance(name, str):
                        raise ValueError
                    scans.append((name, rows))
            if "nested_loop" in node:
                product = 1
                loops = node["nested_loop"]
                if not isinstance(loops, list):
                    raise ValueError
                for item in loops:
                    if not isinstance(item, dict) or not isinstance(item.get("table"), dict):
                        raise ValueError
                    product *= _rows(item["table"])
                products.append(product)
            for child in node.values():
                if isinstance(child, dict):
                    pending.append(child)
                elif isinstance(child, list):
                    pending.extend(child)
        return ExplainSummary(
            tuple(scans),
            max(products, default=0),
            flags["using_filesort"],
            flags["using_temporary_table"],
        )
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise GatewayError("DB_ERROR", "COST", "invalid JSON execution plan") from None


def _rows(table: dict[str, Any]) -> int:
    value = table.get("rows_examined_per_scan", table.get("rows"))
    if type(value) is not int or value < 0:
        raise ValueError("missing or invalid row estimate")
    return value


def check_cost(summary: ExplainSummary, settings: Settings) -> list[str]:
    if (
        any(rows > settings.cost_full_scan_rows for _, rows in summary.full_scans)
        or summary.max_rows_product > settings.cost_max_rows_product
    ):
        raise GatewayError("COST_EXCEEDED", "COST", "请缩小查询范围")
    warnings = []
    if summary.using_filesort:
        warnings.append("USING_FILESORT")
    if summary.using_temporary:
        warnings.append("USING_TEMPORARY")
    return warnings
