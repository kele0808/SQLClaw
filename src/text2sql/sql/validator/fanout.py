"""Reject aggregates exposed to uncontrolled join fan-out."""

from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from text2sql.execution.errors import GatewayError
from text2sql.metadata.snapshot import SchemaSnapshot
from text2sql.sql.validator.joins import JoinEvidence, origin


def validate_fanout(
    query: exp.Query, evidence: tuple[JoinEvidence, ...], snapshot: SchemaSnapshot
) -> None:
    for scope in traverse_scope(query):
        joins = [item for item in evidence if item.scope.expression is scope.expression]
        fanouts = [item for item in joins if item.step and item.step.fans_out and not item.aligned]
        if not fanouts:
            continue
        # Every join source is tracked by alias. Distinct aliases of the same
        # physical table can have different grains and must stay separate.
        leaves = {item.target_alias for item in fanouts}
        incoming = {item.target_alias: item.source_alias for item in joins}

        def ancestors(alias: str, incoming: dict[str, str] = incoming) -> set[str]:
            found = set()
            while alias in incoming and incoming[alias] not in found:
                alias = incoming[alias]
                found.add(alias)
            return found

        independent = any(
            a != b and a not in ancestors(b) and b not in ancestors(a)
            for a in leaves
            for b in leaves
        )
        final_aliases = {
            item.target_alias
            for item in joins
            if leaves <= (ancestors(item.target_alias) | {item.target_alias})
        }
        aggregates = [
            node
            for node in scope.expression.find_all(exp.AggFunc)
            if node.find_ancestor(exp.Select) is scope.expression
        ]
        for aggregate in aggregates:
            if isinstance(aggregate, (exp.Min, exp.Max)):
                continue
            argument = aggregate.this
            if (
                isinstance(aggregate, exp.Count)
                and isinstance(argument, exp.Distinct)
                and len(argument.expressions) == 1
            ):
                value = argument.expressions[0]
                if isinstance(value, exp.Column):
                    source = origin(scope, value)
                    table = snapshot.table(source[0]) if source else None
                    if (
                        source
                        and table
                        and any(
                            index.is_primary and index.columns == (source[1],)
                            for index in table.indexes
                        )
                    ):
                        continue
            columns = list(aggregate.find_all(exp.Column))
            if not independent and columns and all(c.table in final_aliases for c in columns):
                continue
            raise GatewayError(
                "FANOUT_UNSAFE", "SEMANTIC", "aggregate grain is unsafe across this join"
            )
