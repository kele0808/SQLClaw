"""One policy entry point for compiled and fallback SQL before execution."""

from collections.abc import Mapping
from dataclasses import dataclass
from time import monotonic
from types import MappingProxyType
from typing import Literal

from text2sql.core.config import Settings
from text2sql.execution.errors import GatewayError
from text2sql.metadata.stale import StaleSet
from text2sql.release.bundle import ReleaseBundle
from text2sql.security.principals import Principal
from text2sql.sql.validator.ast_rules import AstLimits, parse_query
from text2sql.sql.validator.fanout import validate_fanout
from text2sql.sql.validator.joins import validate_joins
from text2sql.sql.validator.objects import resolve_objects
from text2sql.sql.validator.permissions import validate_permissions
from text2sql.sql.validator.rewrite import bound_result


@dataclass(frozen=True)
class ExecutionRequest:
    sql: str
    principal: Principal
    bundle: ReleaseBundle
    stale: StaleSet
    plan_mode: Literal["IR", "FALLBACK_SQL"]
    query_id: str
    max_rows: int
    # Trusted retrieval scope. Empty defaults deny every business object.
    allowed_tables: frozenset[str] = frozenset()
    allowed_edges: frozenset[str] = frozenset()
    deadline_monotonic: float | None = None

    def timeout(self, limit: float) -> float:
        """Cap each phase separately so EXPLAIN consumes part of the SELECT budget."""
        if self.deadline_monotonic is None:
            return limit
        remaining = self.deadline_monotonic - monotonic()
        if remaining <= 0:
            raise GatewayError("TIMEOUT", "EXECUTION", "查询已超时")
        return min(limit, remaining)


@dataclass(frozen=True)
class ValidatedSql:
    sql: str
    tables: frozenset[str]
    edges_used: tuple[str, ...]
    pii_projections: Mapping[int, tuple[str, str]]


def validate_sql(req: ExecutionRequest, settings: Settings) -> ValidatedSql:
    """Return qualified, authorized SQL without opening any database connection.

    Qualification must precede join and PII checks so aliases and stars have
    explicit sources. LIMIT rewriting runs last and copies the AST, preserving
    the column positions used by the masking policy. Caller-supplied plan_mode
    is audit context, never a reason to bypass these checks.
    """
    if not 0 < req.max_rows <= settings.max_rows:
        raise ValueError("request row budget exceeds gateway configuration")
    limits = AstLimits(
        settings.max_sql_length, settings.max_join_tables, settings.max_subquery_depth
    )
    tree = parse_query(req.sql, req.bundle.db_version, limits)
    objects = resolve_objects(tree, req.bundle.snapshot, req.stale)
    graph = req.bundle.join_graph.without(req.stale)
    evidence = validate_joins(objects.query, graph)
    validate_fanout(objects.query, evidence, req.bundle.snapshot)
    masks = validate_permissions(objects.query, req.bundle.semantic, req.principal.role)
    rewritten = bound_result(objects.query, req.max_rows)
    return ValidatedSql(
        rewritten.sql(dialect="mysql"),
        objects.tables,
        tuple(sorted({item.step.edge_id for item in evidence if item.step})),
        MappingProxyType(masks),
    )
