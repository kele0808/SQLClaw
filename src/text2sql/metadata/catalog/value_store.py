"""Store and search value-index builds (Spec 02 4.11). Callers own the transaction.

A build is written in one transaction after all values are collected, so a
reader sees either the previous build or the complete new one. Only the
latest `KEEP_BUILDS` builds of a data source are kept; older ones are deleted
(the child rows go with them through `ON DELETE CASCADE`).
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, insert, select, text
from sqlalchemy.orm import Session

from text2sql.metadata.catalog.models import (
    MetadataDatasource,
    MetadataSnapshot,
    MetadataValue,
    MetadataValueBuild,
    MetadataValueColumn,
)
from text2sql.metadata.collector.values import CollectedColumn
from text2sql.metadata.value_index import ColumnDecision, normalize_value, query_terms
from text2sql.observability.trace_context import get_trace_id

KEEP_BUILDS = 2
MAX_FUZZY_SPAN = 32


@dataclass(frozen=True)
class ValueBuildSummary:
    build_id: int
    datasource_id: str
    snapshot_id: int
    indexed_column_count: int
    skipped_column_count: int
    value_count: int
    created_at: datetime
    created_by: str


@dataclass(frozen=True)
class ValueHit:
    column_key: str  # "table.column"
    value: str
    score: float  # 1.0 for an exact match, otherwise pg_trgm word similarity
    exact: bool


def save_value_build(
    session: Session,
    *,
    datasource_id: str,
    snapshot_id: int,
    decisions: Sequence[ColumnDecision],
    collected: Sequence[CollectedColumn],
    created_by: str,
    declared_values: Mapping[str, tuple[str, ...]] | None = None,
) -> int:
    """Serialize publication and retention per datasource, after MySQL collection."""
    session.execute(
        select(MetadataDatasource.datasource_id)
        .where(MetadataDatasource.datasource_id == datasource_id)
        .with_for_update()
    )
    snapshot = session.get(MetadataSnapshot, snapshot_id)
    if snapshot is None or snapshot.datasource_id != datasource_id:
        raise ValueError("snapshot does not belong to this datasource")

    declared = declared_values or {}
    by_key = {c.key: c for c in collected}
    rows: list[tuple[str, str | None, tuple[tuple[str | None, str], ...]]] = []
    for decision in decisions:
        found = by_key.get(decision.key)
        if decision.eligible and found is None and decision.key not in declared:
            raise ValueError(f"missing collection result for {decision.key}")
        reason = decision.skip_reason or (found.skip_reason if found else None)
        values = found.values if found is not None and reason is None else ()
        if any((tenant is None) != (decision.tenant_column is None) for tenant, _ in values):
            raise ValueError(f"tenant key mismatch for {decision.key}")
        if public := declared.get(decision.key):
            # A declaration can cover large tables without a business read.
            # Preserve scoped samples, including other values in the same column.
            values = tuple(dict.fromkeys((*values, *((None, v) for v in public))))
            reason = None
        rows.append((decision.key, reason, values))
    build = MetadataValueBuild(
        datasource_id=datasource_id,
        snapshot_id=snapshot_id,
        indexed_column_count=sum(1 for row in rows if row[1] is None),
        skipped_column_count=sum(1 for row in rows if row[1] is not None),
        value_count=sum(len(row[2]) for row in rows),
        created_by=created_by,
        trace_id=get_trace_id(),
    )
    session.add(build)
    session.flush()
    columns = [
        MetadataValueColumn(
            build_id=build.id,
            column_key=key,
            skip_reason=skip_reason,
            value_count=len(column_values),
        )
        for key, skip_reason, column_values in rows
    ]
    session.add_all(columns)
    session.flush()
    for column, (key, _, column_values) in zip(columns, rows, strict=True):
        if column_values:
            session.execute(
                insert(MetadataValue),
                [
                    {
                        "build_id": build.id,
                        "column_id": column.id,
                        "tenant_key": tenant,
                        "is_declared": tenant is None and value in declared.get(key, ()),
                        "value": value,
                        "value_norm": normalize_value(value),
                    }
                    for tenant, value in column_values
                ],
            )
    keep = (
        select(MetadataValueBuild.id)
        .where(MetadataValueBuild.datasource_id == datasource_id)
        .order_by(MetadataValueBuild.id.desc())
        .limit(KEEP_BUILDS)
    )
    session.execute(
        delete(MetadataValueBuild).where(
            MetadataValueBuild.datasource_id == datasource_id,
            MetadataValueBuild.id.not_in(keep.scalar_subquery()),
        )
    )
    return build.id


def latest_value_build(session: Session, datasource_id: str) -> ValueBuildSummary | None:
    build = session.scalars(
        select(MetadataValueBuild)
        .where(MetadataValueBuild.datasource_id == datasource_id)
        .order_by(MetadataValueBuild.id.desc())
        .limit(1)
    ).first()
    if build is None:
        return None
    return ValueBuildSummary(
        build_id=build.id,
        datasource_id=build.datasource_id,
        snapshot_id=build.snapshot_id,
        indexed_column_count=build.indexed_column_count,
        skipped_column_count=build.skipped_column_count,
        value_count=build.value_count,
        created_at=build.created_at,
        created_by=build.created_by,
    )


def value_columns(session: Session, build_id: int) -> list[tuple[str, str | None, int]]:
    """`(column_key, skip_reason, value_count)` for every column the build considered."""
    rows = session.execute(
        select(
            MetadataValueColumn.column_key,
            MetadataValueColumn.skip_reason,
            MetadataValueColumn.value_count,
        )
        .where(MetadataValueColumn.build_id == build_id)
        .order_by(MetadataValueColumn.column_key)
    )
    return [(key, reason, count) for key, reason, count in rows]


# Use one statement so concurrent retention cannot switch builds between
# matching paths. Inlining the scope lets each path use its own index.
_SEARCH_SQL = text(
    """
    WITH scoped AS NOT MATERIALIZED (
        SELECT c.column_key, v.value, v.value_norm
        FROM metadata_value v JOIN metadata_value_column c ON c.id = v.column_id
        WHERE v.build_id = (
            SELECT max(id) FROM metadata_value_build WHERE datasource_id = :datasource
        )
          AND (v.tenant_key IS NOT DISTINCT FROM :tenant
               OR (v.tenant_key IS NULL AND v.is_declared))
          AND (:all_columns OR c.column_key = ANY(CAST(:columns AS text[])))
    ), hits AS (
        SELECT column_key, value, 1.0 AS score, true AS exact
        FROM scoped WHERE value_norm = ANY(CAST(:grams AS text[]))
        UNION ALL
        SELECT column_key, value, word_similarity(span, value_norm), false
        FROM unnest(CAST(:spans AS text[])) AS terms(span)
        JOIN scoped ON span <% value_norm
    )
    SELECT column_key, value, max(score) AS score, bool_or(exact) AS exact
    FROM hits
    GROUP BY column_key, value
    ORDER BY exact DESC, score DESC, column_key, value
    LIMIT :limit
    """
)


def search_values(
    session: Session,
    *,
    datasource_id: str,
    text_value: str,
    tenant_key: str | None,
    limit: int = 10,
    min_score: float = 0.6,
    columns: Collection[str] | None = None,
) -> list[ValueHit]:
    """Values of the latest build that appear in, or resemble part of, `text_value`.

    Exact: a normalised substring of the question equals a value ("华东区").
    Fuzzy: pg_trgm `word_similarity(span, value) >= min_score` ("华东精密" ->
    "华东精密有限公司"). Returns [] when the data source has no build yet.
    """
    if limit <= 0 or (columns is not None and not columns):
        return []
    terms = query_terms(text_value)
    if not terms.grams and not terms.spans:
        return []
    # pg_trgm reads the threshold from this transaction-local setting.
    session.execute(
        text("SELECT set_config('pg_trgm.word_similarity_threshold', :t, true)"),
        {"t": str(min_score)},
    )
    rows = session.execute(
        _SEARCH_SQL,
        {
            "datasource": datasource_id,
            "tenant": tenant_key,
            "all_columns": columns is None,
            "columns": list(columns or ()),
            "grams": list(terms.grams),
            "spans": [span for span in terms.spans if len(span) <= MAX_FUZZY_SPAN],
            "limit": limit,
        },
    )
    return [
        ValueHit(key, value, round(float(score), 4), exact) for key, value, score, exact in rows
    ]
