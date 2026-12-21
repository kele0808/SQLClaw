"""Authorize sensitive references and identify final projections to mask."""

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope

from text2sql.execution.errors import GatewayError
from text2sql.security.principals import Role
from text2sql.semantic.catalog import SemanticModel
from text2sql.sql.validator.joins import origin


def _deny() -> GatewayError:
    return GatewayError("PERMISSION_DENIED", "PERMISSION", "sensitive field use is not permitted")


def _public_projection(scope: Scope, name: str) -> bool:
    """Require a sensitive bare column to remain visible through every parent.

    Masking addresses final output positions. An intermediate projection that
    disappears, becomes an expression or has ambiguous passthrough cannot be
    safely mapped to a final cell, so it must be rejected.
    """
    current = scope
    while current.parent is not None:
        parent = current.parent
        aliases = {alias for alias, source in parent.sources.items() if source is current}
        outputs = []
        if not isinstance(parent.expression, exp.Select):
            return False
        for item in parent.expression.selects:
            value = item.this if isinstance(item, exp.Alias) else item
            if isinstance(value, exp.Column) and value.table in aliases and value.name == name:
                outputs.append(item.alias_or_name)
        if len(outputs) != 1:
            return False
        name = outputs[0]
        current = parent
    return True


def validate_permissions(
    query: exp.Query, semantic: SemanticModel, role: Role
) -> dict[int, tuple[str, str]]:
    projections: dict[int, tuple[str, str]] = {}
    scopes = list(traverse_scope(query))
    if not scopes:
        raise _deny()
    root = scopes[-1]
    for scope in scopes:
        if not isinstance(scope.expression, exp.Select):
            continue
        for column in scope.columns:
            resolved = origin(scope, column)
            if resolved is None:
                continue
            key = ".".join(resolved)
            annotation = semantic.column(key)
            if annotation.sensitivity == "NONE":
                continue
            if annotation.sensitivity == "SECRET" or role == "analyst" or not annotation.masking:
                raise _deny()
            aggregate = column.find_ancestor(exp.AggFunc)
            if (
                isinstance(aggregate, exp.Count)
                and aggregate.find_ancestor(exp.Select) is scope.expression
            ):
                value = aggregate.this
                if isinstance(value, exp.Distinct) and len(value.expressions) == 1:
                    value = value.expressions[0]
                if not isinstance(value, exp.Column):
                    raise _deny()
                continue
            matches = []
            for index, item in enumerate(scope.expression.selects):
                value = item.this if isinstance(item, exp.Alias) else item
                if isinstance(value, exp.Column) and value == column:
                    matches.append((index, item.alias_or_name))
            output_names = {name for _, name in matches}
            for clause in (scope.expression.args.get("order"), scope.expression.args.get("having")):
                if clause is not None and any(
                    c == column or c.name in output_names for c in clause.find_all(exp.Column)
                ):
                    raise _deny()
            parent = column.parent
            if isinstance(parent, exp.Alias):
                parent = parent.parent
            bare = parent is scope.expression
            group = column.find_ancestor(exp.Group)
            if not matches or not (bare or group and group.parent is scope.expression):
                raise _deny()
            if any(not _public_projection(scope, name) for _, name in matches):
                raise _deny()
            if scope is root:
                for index, _ in matches:
                    projections[index] = (key, annotation.masking)
    return projections
