"""Resolve names through tenant views. An index hit is never a confirmed key."""

from collections.abc import Sequence
from dataclasses import dataclass
from time import monotonic

from sqlalchemy.orm import Session
from sqlglot import exp, parse_one

from text2sql.agent.understanding import EntityMention
from text2sql.core.config import get_settings
from text2sql.core.errors import AGENT_DEADLINE_EXCEEDED, NOT_FOUND, VALIDATION_ERROR, AppError
from text2sql.execution.gateway import Gateway
from text2sql.metadata.catalog.value_store import search_values
from text2sql.planner.context import CompileContext
from text2sql.planner.logical_plan import ResolvedFilter
from text2sql.planner.query_ir import QueryIR
from text2sql.planner.resolution import declared_filter
from text2sql.retrieval.keyword import semantic_available
from text2sql.security.principals import Principal
from text2sql.sql.generator.blocks import ident, predicate
from text2sql.sql.validator.pipeline import ExecutionRequest


@dataclass(frozen=True)
class Entity:
    key: int | str
    label: str


@dataclass(frozen=True)
class EntityChoice:
    mention: EntityMention
    options: tuple[Entity, ...]


@dataclass(frozen=True)
class Resolution:
    ir: QueryIR
    choices: tuple[EntityChoice, ...]
    warnings: tuple[str, ...]


class EntityResolver:
    """Share lookups across candidates of one authenticated query only."""

    def __init__(
        self,
        ctx: CompileContext,
        session: Session,
        gateway: Gateway,
        principal: Principal,
        query_id: str,
        question: str,
        *,
        deadline_monotonic: float | None = None,
    ):
        self.ctx = ctx
        self.session = session
        self.gateway = gateway
        self.principal = principal
        self.query_id = query_id
        self.question = question
        self.deadline_monotonic = deadline_monotonic
        self._cache: dict[tuple[str, str], tuple[Entity, ...]] = {}

    def lookup(self, mention: EntityMention) -> tuple[Entity, ...]:
        if self.deadline_monotonic is not None and monotonic() >= self.deadline_monotonic:
            raise AppError(AGENT_DEADLINE_EXCEEDED, "查询已超时", 504)
        key = (mention.dimension, mention.text)
        if key not in self._cache:
            self._cache[key] = self._fetch(mention)
        return self._cache[key]

    def _fetch(self, mention: EntityMention) -> tuple[Entity, ...]:
        model = self.ctx.bundle.semantic
        dim = next((d for d in model.dimensions() if d.name == mention.dimension), None)
        if (
            not dim
            or not dim.entity_lookup
            or not dim.source.key_column
            or (
                mention.text not in self.question
                or not mention.text.strip()
                or not semantic_available(model, self.ctx.stale, ("DIMENSION", dim.name))
            )
        ):
            raise AppError(VALIDATION_ERROR, "实体引用不可用", 422)
        lookup = dim.entity_lookup
        table = dim.source.table
        column = dim.source.column
        label = f"{table}.{column}"
        annotation = model.column(label)
        if (
            annotation.private
            or annotation.deprecated
            or self.ctx.stale.column_or_table_stale(label)
        ):
            raise AppError(VALIDATION_ERROR, "实体标签不可用", 422)
        settings = get_settings()
        maximum = min(lookup.max_candidates, settings.max_rows)
        hits = (
            []
            if annotation.value_index is False
            else search_values(
                self.session,
                datasource_id=settings.datasource_id,
                text_value=mention.text,
                tenant_key=str(self.principal.tenant_id),
                columns={label},
                limit=maximum,
            )
        )
        names = tuple(dict.fromkeys(h.value for h in hits if h.column_key == label))
        condition = (
            ResolvedFilter(label, "IN", names)
            if names
            else ResolvedFilter(
                label, "CONTAINS" if lookup.match == "contains" else "=", (mention.text,)
            )
        )
        # Use the compiler's hex string literals and explicit LIKE escape.
        # Even reviewed defaults pass through the normal gateway policy.
        pk = exp.column(dim.source.key_column, quoted=True)
        query = exp.select(pk.copy(), exp.column(column, quoted=True)).from_(
            exp.to_table(table, quoted=True)
        )
        for item in (
            condition,
            *(declared_filter(table, d) for d in model.defaults.default_filters.get(table, ())),
        ):
            source, field = item.column.split(".", 1)
            if source != table:
                raise AppError(VALIDATION_ERROR, "实体过滤范围无效", 422)
            query = query.where(parse_one(predicate(ident(field), item), read="mysql"))
        sql = query.order_by(pk).limit(maximum + 1).sql(dialect="mysql")
        result = self.gateway.execute(
            ExecutionRequest(
                sql,
                self.principal,
                self.ctx.bundle,
                self.ctx.stale,
                "IR",
                self.query_id,
                maximum,
                deadline_monotonic=self.deadline_monotonic,
            )
        )
        if not result.rows:
            raise AppError(NOT_FOUND, f"未找到名称为 {mention.text} 的{dim.display_name}", 404)
        if result.truncated and len(result.rows) < 2:
            raise AppError(VALIDATION_ERROR, "实体候选超出限制，请提供更完整的名称", 422)
        return tuple(Entity(key, name) for key, name in result.rows[:3])

    def resolve(self, ir: QueryIR, mentions: Sequence[EntityMention]) -> Resolution:
        pending = ir.model_copy(deep=True)
        choices = []
        warnings = []
        seen = set()
        for mention in mentions:
            filters = [f for f in pending.filters if f.dimension == mention.dimension]
            if (
                len(filters) != 1
                or filters[0].op != "="
                or filters[0].values
                or mention.dimension in seen
            ):
                raise AppError(VALIDATION_ERROR, "实体需要唯一的待确认等值过滤条件", 422)
            seen.add(mention.dimension)
            options = self.lookup(mention)
            if len(options) > 1:
                choices.append(EntityChoice(mention, options))
                continue
            entity = options[0]
            filters[0].match_on = "key"
            filters[0].values = [entity.key]
            filters[0].labels = [entity.label]
            if entity.label != mention.text:
                warnings.append(f"'{mention.text}' 按 '{entity.label}' 匹配")
        return Resolution(pending, tuple(choices), tuple(warnings))
