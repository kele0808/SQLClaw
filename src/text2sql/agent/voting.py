"""Compare planned structures without asking another model to choose a winner."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from text2sql.planner.context import Planned, PlanOutcome
from text2sql.planner.query_ir import QueryIR, canonical_ir_hash


@dataclass(frozen=True)
class Vote:
    index: int
    agreement: float
    warning: Literal["LOW_AGREEMENT"] | None = None
    ambiguity: Literal["JOIN_ROLE", "METRIC_DEFINITION"] | None = None
    subject: str | None = None
    alternatives: tuple[int, ...] = ()


def _role_difference(left: QueryIR, right: QueryIR) -> str | None:
    # Normalizing a single role must eliminate the *entire* difference.
    # Reuse the compiler's canonicalization so display labels cannot vote.
    for i, dim in enumerate(left.dimensions):
        for other in right.dimensions:
            if dim.id != other.id or dim.join_role == other.join_role:
                continue
            dimensions = left.dimensions.copy()
            dimensions[i] = dim.model_copy(update={"join_role": other.join_role})
            if canonical_ir_hash(
                left.model_copy(update={"dimensions": dimensions})
            ) == canonical_ir_hash(right):
                return dim.id
    return None


def vote(outcomes: Sequence[PlanOutcome | None]) -> Vote:
    """None denotes a non-analytical candidate. Keep its slot in the denominator."""
    if not outcomes:
        raise ValueError("voting requires at least one candidate")
    groups: dict[str, list[int]] = defaultdict(list)
    plans: dict[int, QueryIR] = {}
    for index, result in enumerate(outcomes):
        if isinstance(result, Planned):
            groups[canonical_ir_hash(result.ir)].append(index)
            plans[index] = result.ir
    total = len(outcomes)
    if not groups:
        return Vote(0, 1.0 if total == 1 else 0.0)
    # Stable sorting preserves candidate number for tied groups, regardless
    # of when each provider request finished.
    ordered = sorted(groups.values(), key=len, reverse=True)
    leader = ordered[0]
    first = leader[0]
    fraction = len(leader) / total
    if len(leader) * 2 > total:
        return Vote(first, fraction)
    if len(ordered) > 1:
        second = ordered[1][0]
        left, right = plans[first], plans[second]
        normalized = left.model_copy(update={"metrics": right.metrics})
        if canonical_ir_hash(normalized) == canonical_ir_hash(right):
            return Vote(
                first,
                fraction,
                ambiguity="METRIC_DEFINITION",
                subject="metrics",
                alternatives=tuple(
                    g[0]
                    for g in ordered
                    if canonical_ir_hash(left.model_copy(update={"metrics": plans[g[0]].metrics}))
                    == canonical_ir_hash(plans[g[0]])
                )[:3],
            )
        role = _role_difference(left, right)
        if role:
            return Vote(
                first,
                fraction,
                ambiguity="JOIN_ROLE",
                subject=role,
                alternatives=(
                    first,
                    *(g[0] for g in ordered[1:] if _role_difference(left, plans[g[0]]) == role),
                )[:3],
            )
    earliest = next(iter(plans))
    count = len(groups[canonical_ir_hash(plans[earliest])])
    return Vote(earliest, count / total, warning="LOW_AGREEMENT")
