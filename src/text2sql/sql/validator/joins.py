"""Resolve join predicates to verified graph edges and grouped source keys."""

from dataclasses import dataclass

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from text2sql.execution.errors import GatewayError
from text2sql.graph.models import JoinGraph, JoinStep


@dataclass(frozen=True)
class JoinEvidence:
    scope: Scope
    source_alias: str
    target_alias: str
    step: JoinStep | None
    aligned: bool


def _reject() -> GatewayError:
    return GatewayError(
        "EDGE_NOT_VERIFIED", "SEMANTIC", "join does not match verified column pairs"
    )


def origin(scope: Scope, column: exp.Column) -> tuple[str, str] | None:
    """Resolve direct column passthrough to a base table, including correlation.

    Computed projections intentionally have no direct origin here. Treating an
    arbitrary expression as a key would invent join evidence. Qualification is
    a precondition, otherwise aliases may not identify their intended source.
    """
    source = scope.sources.get(column.table)
    if source is None and scope.can_be_correlated and scope.parent is not None:
        return origin(scope.parent, column)
    if isinstance(source, exp.Table):
        return source.name, column.name
    if not isinstance(source, Scope) or not isinstance(source.expression, exp.Query):
        return None
    for projection in source.expression.selects:
        if projection.alias_or_name != column.name:
            continue
        value = projection.this if isinstance(projection, exp.Alias) else projection
        return origin(source, value) if isinstance(value, exp.Column) else None
    return None


def unique_on(source: exp.Table | Scope, columns: set[str]) -> bool:
    """Prove uniqueness at exactly the selected derived relation's grain.

    GROUP BY must match the projected join columns. A DISTINCT UNION only
    proves uniqueness when its entire projection is the join key. A LIMIT or
    a few matching sample rows is not evidence for future result sets.
    """
    if not isinstance(source, Scope) or not isinstance(source.expression, exp.Query):
        return False
    query = source.expression
    if not isinstance(query, exp.Query):
        return False
    if isinstance(query, exp.Union) and query.args.get("distinct"):
        return set(query.named_selects) == columns
    group = query.args.get("group")
    if not group:
        return (
            not any(query.find_all(exp.Group)) and any(query.find_all(exp.AggFunc)) and not columns
        )
    grouped = {value.sql() for value in group.expressions}
    projected = set()
    for item in query.selects:
        value = item.this if isinstance(item, exp.Alias) else item
        if item.alias_or_name in columns:
            projected.add(value.sql())
    return projected == grouped and len(projected) == len(columns)


def validate_joins(query: exp.Query, graph: JoinGraph) -> tuple[JoinEvidence, ...]:
    evidence = []
    for scope in traverse_scope(query):
        sources = scope.selected_sources
        for join in scope.expression.args.get("joins") or ():
            right = join.this.alias_or_name
            condition = join.args.get("on")
            if not condition or join.args.get("method") == "NATURAL" or join.kind == "CROSS":
                raise GatewayError(
                    "CARTESIAN_PRODUCT", "SEMANTIC", "join requires explicit column predicates"
                )
            pairs = []
            for term in condition.flatten() if isinstance(condition, exp.And) else (condition,):
                columns = list(term.find_all(exp.Column))
                aliases = {c.table for c in columns}
                if (
                    isinstance(term, (exp.EQ, exp.NullSafeEQ))
                    and isinstance(term.this, exp.Column)
                    and isinstance(term.expression, exp.Column)
                    and len(aliases) == 2
                ):
                    a, b = term.this, term.expression
                    if a.table == right:
                        a, b = b, a
                    if b.table != right:
                        raise _reject()
                    pairs.append((a, b))
                elif len(aliases) > 1 or isinstance(term, exp.Or):
                    raise _reject()
            if not pairs or len({a.table for a, _ in pairs}) != 1:
                raise _reject()
            left = pairs[0][0].table
            if left not in sources or right not in sources:
                raise _reject()
            left_unique = unique_on(sources[left][1], {a.name for a, _ in pairs})
            right_unique = unique_on(sources[right][1], {b.name for _, b in pairs})
            if left_unique and right_unique:
                evidence.append(JoinEvidence(scope, left, right, None, True))
                continue
            originals = [(origin(scope, a), origin(scope, b)) for a, b in pairs]
            if any(a is None or b is None for a, b in originals):
                raise _reject()
            concrete = [(a, b) for a, b in originals if a is not None and b is not None]
            if len({a[0] for a, _ in concrete}) != 1 or len({b[0] for _, b in concrete}) != 1:
                raise _reject()
            step = graph.find_edge_by_columns(
                concrete[0][0][0],
                [a[1] for a, _ in concrete],
                concrete[0][1][0],
                [b[1] for _, b in concrete],
            )
            if step is None:
                raise _reject()
            evidence.append(JoinEvidence(scope, left, right, step, right_unique))
    return tuple(evidence)
