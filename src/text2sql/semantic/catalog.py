"""Runtime lookups over validated definitions. Staleness is evaluated on every request."""

import hashlib
import json
from collections.abc import Mapping
from fnmatch import fnmatchcase
from types import MappingProxyType

from text2sql.metadata.snapshot import ObjectType
from text2sql.metadata.stale import StaleSet
from text2sql.semantic.models import (
    ColumnAnnotation,
    Defaults,
    DimensionDef,
    DomainDef,
    EnumDef,
    ExampleDef,
    JoinPathDef,
    MetricDef,
    SemanticDefinitions,
    SemanticIssue,
    TermDef,
)

type Key = tuple[ObjectType, str]


def content_hash(defs: SemanticDefinitions) -> str:
    canonical = json.dumps(defs.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def domains_for(domains: tuple[DomainDef, ...], table: str) -> tuple[str, ...]:
    return tuple(d.name for d in domains if any(fnmatchcase(table, p) for p in d.tables))


class SemanticModel:
    def __init__(
        self,
        defs: SemanticDefinitions,
        anchors: dict[str, str],
        dependencies: dict[Key, set[Key]],
        examples: dict[str, set[Key]],
        warnings: tuple[SemanticIssue, ...],
    ):
        self.name = defs.model.name
        self.content_hash = content_hash(defs)
        self.warnings = warnings
        self._defs = defs.model_copy(deep=True)
        self._anchors = anchors
        self._dependencies = {k: frozenset(v) for k, v in dependencies.items()}
        self._examples = {k: frozenset(v) for k, v in examples.items()}
        self._metrics = {
            m.name: m.model_copy(update={"domain": m.domain or self._domain(anchors[m.name])})
            for m in defs.metrics
        }
        self._dimensions = {
            d.name: d.model_copy(update={"domain": d.domain or self._domain(d.source.table)})
            for d in defs.dimensions
        }
        self._enums = {e.column: e for e in defs.enums}

    def definitions(self) -> SemanticDefinitions:
        """Return an independent copy for per-request catalog projection."""
        return self._defs.model_copy(deep=True)

    @property
    def defaults(self) -> Defaults:
        return self._defs.defaults.model_copy(deep=True)

    def metric(self, name: str) -> MetricDef:
        return self._metrics[name]

    def metrics(self, *, include_deprecated: bool = False) -> tuple[MetricDef, ...]:
        return tuple(
            m for m in self._metrics.values() if include_deprecated or m.status != "DEPRECATED"
        )

    def dimension(self, name: str) -> DimensionDef:
        return self._dimensions[name]

    def dimensions(self, *, include_deprecated: bool = False) -> tuple[DimensionDef, ...]:
        return tuple(
            d for d in self._dimensions.values() if include_deprecated or d.status != "DEPRECATED"
        )

    def anchor_table(self, metric: str) -> str:
        return self._anchors[metric]

    def join_paths(self, dimension: str, from_table: str) -> tuple[JoinPathDef, ...]:
        return tuple(p for p in self.dimension(dimension).join_paths if p.from_table == from_table)

    def default_join_path(self, dimension: str, from_table: str) -> JoinPathDef | None:
        return next((p for p in self.join_paths(dimension, from_table) if p.default), None)

    def enum(self, column_key: str) -> EnumDef | None:
        return self._enums.get(column_key)

    def terms(self) -> tuple[TermDef, ...]:
        return self._defs.terms

    def column(self, column_key: str) -> ColumnAnnotation:
        return self._defs.columns.get(column_key, ColumnAnnotation())

    def tenant_key_columns(self) -> frozenset[str]:
        return frozenset(k for k, v in self._defs.columns.items() if v.role == "tenant_key")

    def value_index_args(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        columns = self._defs.columns
        return (
            tuple(sorted(k for k, v in columns.items() if v.value_index)),
            tuple(sorted(k for k, v in columns.items() if v.value_index is False or v.private)),
        )

    def declared_values(self) -> dict[str, tuple[str, ...]]:
        return {k: v.values for k, v in self._defs.columns.items() if v.values}

    def dependencies(self) -> Mapping[Key, frozenset[Key]]:
        return MappingProxyType(self._dependencies)

    def domains(self) -> tuple[DomainDef, ...]:
        return self._defs.model.domains

    def domain_of_table(self, table: str) -> tuple[str, ...]:
        return domains_for(self.domains(), table)

    def _domain(self, table: str) -> str | None:
        return next(iter(self.domain_of_table(table)), None)

    def example_dependencies(self, example_id: str) -> frozenset[Key]:
        return self._examples[example_id]

    def unavailable_reason(self, example: ExampleDef, stale: StaleSet | None = None) -> str | None:
        if example.status != "VERIFIED":
            return example.status
        for kind, name in sorted(self.example_dependencies(example.id)):
            if stale and (
                stale.is_stale(kind, name) or kind == "COLUMN" and stale.column_or_table_stale(name)
            ):
                return f"STALE {kind} {name}"
            if (
                (kind == "METRIC" and self.metric(name).status == "DEPRECATED")
                or (kind == "DIMENSION" and self.dimension(name).status == "DEPRECATED")
                or (kind == "ENUM" and self._enums[name].status == "DEPRECATED")
                or (kind == "COLUMN" and self.column(name).deprecated)
            ):
                return f"DEPRECATED {kind} {name}"
        return None

    def examples(self, stale: StaleSet | None = None) -> tuple[ExampleDef, ...]:
        return tuple(
            e.model_copy(deep=True)
            for e in self._defs.examples
            if not self.unavailable_reason(e, stale)
        )
