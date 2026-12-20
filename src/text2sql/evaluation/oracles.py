"""Closed set of business assertions on aligned predictions. Never evaluate code."""

from collections.abc import Sequence
from typing import Any

from text2sql.evaluation.comparison import ResultSet
from text2sql.evaluation.dataset import Oracle


def _valid(rule: Oracle, values: list[tuple[Any, ...]]) -> bool:
    if rule.kind == "UNIQUE_KEYS":
        return len(set(values)) == len(values)
    for row in values:
        if None in row:
            continue
        if rule.kind == "NON_NEGATIVE" and row[0] < 0:
            return False
        if rule.kind == "LTE_COLUMN" and row[0] > row[1]:
            return False
        if rule.kind == "RANGE" and not rule.min <= row[0] <= rule.max:
            return False
    return True


def check_oracles(
    rules: Sequence[Oracle], gold: ResultSet, pred: ResultSet, mapping: tuple[int, ...] | None
) -> list[dict[str, str]]:
    issues = []
    for rule in rules:
        names = (
            rule.columns
            if rule.kind == "UNIQUE_KEYS"
            else tuple(filter(None, (rule.column, rule.other)))
        )
        try:
            if mapping is None or any(gold.columns.count(n) != 1 for n in names):
                raise ValueError
            indices = [mapping[gold.columns.index(n)] for n in names]
            if _valid(rule, [tuple(row[i] for i in indices) for row in pred.rows]):
                continue
            kind: str = rule.kind
        except (IndexError, ValueError, TypeError):
            kind = "ORACLE_UNRESOLVED"
        issues.append({"kind": kind, "column": ",".join(names), "detail": rule.kind})
    return issues
