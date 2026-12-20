"""Result equivalence for acceptance fixtures. No dependency on SQL spelling."""

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from itertools import islice
from typing import Any, Literal

type Row = tuple[Any, ...]
type Mapping = tuple[int, ...]
type Reason = Literal[
    "MATCH", "ROW_COUNT", "NO_COLUMN_ALIGNMENT", "VALUES", "ORDER", "TOO_MANY_EXTRA_COLUMNS"
]


@dataclass(frozen=True)
class ResultSet:
    columns: tuple[str, ...]
    rows: tuple[Row, ...]

    def __post_init__(self) -> None:
        if any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError("row width does not match column count")


@dataclass(frozen=True)
class CompareOptions:
    order_sensitive: bool = False
    float_abs_tol: float = 1e-4
    float_rel_tol: float = 1e-6
    max_extra_columns: int = 4


@dataclass(frozen=True)
class CompareResult:
    match: bool
    reason: Reason
    column_mapping: Mapping | None = None
    inflated: bool = False


def _normalize(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    return value.decode("utf-8") if isinstance(value, bytes) else value


def _numeric(value: Any) -> bool:
    return type(value) in (Decimal, int, float)


def _equal(a: Any, b: Any, opts: CompareOptions) -> bool:
    if not (_numeric(a) and _numeric(b)):
        return type(a) is type(b) and bool(a == b)
    if isinstance(a, float) or isinstance(b, float):
        return math.isclose(
            float(a), float(b), rel_tol=opts.float_rel_tol, abs_tol=opts.float_abs_tol
        )
    if isinstance(a, Decimal) and isinstance(b, Decimal) and a != b:
        # MySQL derives AVG scale from its input expression. Preserve integer
        # precision for DECIMAL(65,s) even when Python's default context is 28.
        quantum = max(a.as_tuple().exponent, b.as_tuple().exponent)
        if isinstance(quantum, int):
            unit = Decimal((0, (1,), quantum))
            with localcontext() as ctx:
                ctx.prec = max(70, len(a.as_tuple().digits) + 1, len(b.as_tuple().digits) + 1)
                return a.quantize(unit, ROUND_HALF_EVEN) == b.quantize(unit, ROUND_HALF_EVEN)
    return bool(a == b)


def _sort_key(row: Row) -> Row:
    return tuple(("number", v) if _numeric(v) else (type(v).__name__, v) for v in row)


def _same_order(left: Sequence[Row], right: Sequence[Row], opts: CompareOptions) -> bool:
    return all(
        _equal(a, b, opts)
        for lhs, rhs in zip(left, right, strict=True)
        for a, b in zip(lhs, rhs, strict=True)
    )


def _multiset(left: Sequence[Row], right: Sequence[Row], opts: CompareOptions) -> bool:
    a, b = sorted(left, key=_sort_key), sorted(right, key=_sort_key)
    if _same_order(a, b, opts):
        return True
    if not any(isinstance(v, (float, Decimal)) for rows in (a, b) for row in rows for v in row):
        return False
    # Approximate equality is not transitive. Sorted pairs can be wrong for
    # nearly equal first columns. Find distinct matches via augmenting paths.
    owner: dict[int, int] = {}
    for start in range(len(a)):
        pending = [start]
        parent: dict[int, tuple[int, int]] = {}
        seen: set[int] = set()
        for i in pending:
            for j, r in enumerate(b):
                if j in seen or not _same_order([a[i]], [r], opts):
                    continue
                seen.add(j)
                if j not in owner:
                    owner[j] = i
                    while i != start:
                        i, j = parent[i]
                        owner[j] = i
                    break
                parent[owner[j]] = (i, j)
                pending.append(owner[j])
            else:
                continue
            break
        else:
            return False
    return True


def _mappings(choices: list[list[int]]) -> Iterator[Mapping]:
    return islice(_distinct_projections(choices), 1000)


def _distinct_projections(choices: list[list[int]]) -> Iterator[Mapping]:
    # Prune repeated columns before charging the 1,000-projection budget.
    # Try constrained columns first and bound dead ends as well as full maps.
    order = sorted(range(len(choices)), key=lambda i: len(choices[i]))
    pending: list[tuple[int, Mapping]] = [(0, ())]
    for _ in range(1000 * max(1, len(order))):
        if not pending:
            break
        depth, prefix = pending.pop()
        if depth == len(order):
            yield tuple(value for _, value in sorted(zip(order, prefix, strict=True)))
            continue
        pending.extend(
            (depth + 1, (*prefix, j)) for j in reversed(choices[order[depth]]) if j not in prefix
        )


def _project(rows: Sequence[Row], mapping: Mapping) -> list[Row]:
    return [tuple(row[i] for i in mapping) for row in rows]


def _inflated(left: list[Row], right: list[Row], choices: list[list[int]]) -> bool:
    if not left:
        return False

    def numeric_columns(rows: list[Row]) -> set[int]:
        return {i for i, col in enumerate(zip(*rows, strict=True)) if all(map(_numeric, col))}

    metrics = numeric_columns(left)
    candidates = sorted(numeric_columns(right))
    # Align dimensions before measures, so a larger count cannot change the
    # correspondence between groups. A strict increase is required.
    order = sorted(range(len(choices)), key=lambda i: i in metrics)
    for mapping in _mappings([candidates if i in metrics else c for i, c in enumerate(choices)]):
        gold = sorted(_project(left, tuple(order)), key=_sort_key)
        pred = sorted(_project(right, tuple(mapping[i] for i in order)), key=_sort_key)
        pairs = [
            (a, b)
            for lhs, rhs in zip(gold, pred, strict=True)
            for a, b in zip(lhs, rhs, strict=True)
        ]
        if all(b >= a if _numeric(a) else a == b for a, b in pairs) and any(
            _numeric(a) and b > a for a, b in pairs
        ):
            return True
    return False


def compare_results(
    gold: ResultSet, pred: ResultSet, opts: CompareOptions = CompareOptions()
) -> CompareResult:
    if len(gold.rows) != len(pred.rows):
        return CompareResult(False, "ROW_COUNT")
    if len(pred.columns) - len(gold.columns) > opts.max_extra_columns:
        return CompareResult(False, "TOO_MANY_EXTRA_COLUMNS")
    left, right = [[tuple(map(_normalize, row)) for row in result.rows] for result in (gold, pred)]
    identity = tuple(range(len(gold.columns)))
    if len(gold.columns) == len(pred.columns) and _same_order(left, right, opts):
        return CompareResult(True, "MATCH", identity)
    choices = [
        [
            j
            for j in range(len(pred.columns))
            if _multiset(_project(left, (i,)), _project(right, (j,)), opts)
        ]
        for i in range(len(gold.columns))
    ]
    unordered = None
    for mapping in _mappings(choices):
        projected = _project(right, mapping)
        if _multiset(left, projected, opts):
            if not opts.order_sensitive or _same_order(left, projected, opts):
                return CompareResult(True, "MATCH", mapping)
            unordered = mapping
    if unordered is not None:
        return CompareResult(False, "ORDER", unordered)
    return CompareResult(
        False,
        "VALUES" if all(choices) else "NO_COLUMN_ALIGNMENT",
        inflated=_inflated(left, right, choices),
    )
