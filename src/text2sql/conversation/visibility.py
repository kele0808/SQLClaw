"""Reauthorize historical dependencies before display or reuse."""

from sqlalchemy.orm import Session

from text2sql.agent.records import QueryExecution
from text2sql.agent.visibility import TableScope
from text2sql.clarify.ambiguity import Clarification
from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.metadata.stale import StaleSet
from text2sql.planner.ir_edit import apply_edits
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import load_bundle
from text2sql.security.access import allowed_tables
from text2sql.security.principals import Principal
from text2sql.sql.validator.ast_rules import AstLimits, parse_query
from text2sql.sql.validator.objects import resolve_objects
from text2sql.sql.validator.permissions import validate_permissions


def require_query_access(session: Session, actor: Principal, query: QueryExecution) -> None:
    """Call after checking ownership. Use pinned identities and the reader's live grants."""
    if not (query.sql or query.ir or query.clarification or query.lineage):
        return
    denied = AppError("TABLE_ACCESS_REQUIRED", "请申请表权限", 403)
    if query.release_id is None:
        raise denied
    try:
        bundle = load_bundle(session, query.release_id)
        if bundle.datasource_id != query.datasource_id:
            raise denied
        permitted = allowed_tables(session, actor, bundle)
        if not permitted or any(
            not permitted.issuperset(item["source_tables"]) for item in query.lineage
        ):
            raise denied
        if query.sql:
            # Metric lineage can omit dimensions, joins, and nested predicates.
            settings = get_settings()
            limits = AstLimits(
                settings.max_sql_length, settings.max_join_tables, settings.max_subquery_depth
            )
            tree = parse_query(query.sql, bundle.db_version, limits)
            objects = resolve_objects(tree, bundle.snapshot, StaleSet(frozenset()))
            if not permitted.issuperset(objects.tables):
                raise denied
            validate_permissions(objects.query, bundle.semantic, actor.role)
        if query.ir or query.clarification:
            scope = TableScope(bundle, permitted)
            if query.ir:
                scope.check(QueryIR.model_validate(query.ir))
            if query.clarification:
                pending = Clarification.model_validate(query.clarification)
                scope.check(pending.pending_ir)
                for option in pending.options:
                    scope.check(apply_edits(pending.pending_ir, option.edits))
    except (AppError, ValueError, KeyError, TypeError):
        # Never disclose identifiers or database diagnostics on an unresolved dependency.
        raise AppError("TABLE_ACCESS_REQUIRED", "请申请表权限", 403) from None
