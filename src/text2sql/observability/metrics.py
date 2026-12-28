"""Tenant-scoped delivery metrics from one PostgreSQL statement snapshot."""

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.orm import Session


class Metrics(BaseModel):
    total: int
    by_status: dict[str, int]
    fallback_ratio: float | None
    fallback_by_reason: dict[str, float]
    clarification_ratio: float | None
    abandonment_ratio: float | None
    adjustment_ratio: float | None
    repair_success: dict[str, float]
    p50_ms: float | None
    p95_ms: float | None
    llm_tokens: int
    trace_coverage: float | None
    open_stale: int
    draft_ratio: float | None


# Keep business text out of the projection. DISTINCT prevents multiple LLM
# attempts within a single repair from weighting that query more heavily.
# Only mature clarifications have had a full day to receive a response.
_METRICS = text("""
WITH turns AS (
    SELECT query_id, parent_query_id, principal_id, status, plan_mode,
           fallback_reason, created_at, finished_at, has_edits, used_draft,
           elapsed_ms, llm_input_tokens + llm_output_tokens AS tokens,
           trace_id, row_count
    FROM query_execution
    WHERE datasource_id = :source AND tenant_id = :tenant AND principal_id > 0
      AND created_at BETWEEN now() - make_interval(days => :days) AND now()
), statuses AS (
    SELECT status, count(*) AS n FROM turns GROUP BY status
), reasons AS (
    SELECT coalesce(fallback_reason, 'UNKNOWN') AS reason,
           count(*)::float / (SELECT count(*) FROM turns) AS ratio
    FROM turns WHERE plan_mode = 'FALLBACK_SQL' GROUP BY 1
), repairs AS (
    SELECT DISTINCT t.query_id, t.status, e.detail->>'repair_category' AS category
    FROM turns t JOIN query_trace_event e USING (query_id)
    WHERE t.status <> 'running' AND e.detail->>'repair_category' IS NOT NULL
), success AS (
    SELECT category, avg((status = 'completed')::int) AS ratio
    FROM repairs GROUP BY category
), mature AS (
    SELECT NOT EXISTS (
        SELECT 1 FROM turns child
        WHERE child.parent_query_id = parent.query_id
          AND child.principal_id = parent.principal_id
          AND child.created_at BETWEEN parent.finished_at
                                   AND parent.finished_at + interval '24 hours'
    ) AS abandoned
    FROM turns parent
    WHERE status = 'needs_clarification' AND finished_at <= now() - interval '24 hours'
)
SELECT count(*) AS total,
       coalesce((SELECT jsonb_object_agg(status,n) FROM statuses), '{}') AS by_status,
       avg(coalesce(plan_mode = 'FALLBACK_SQL',false)::int) AS fallback_ratio,
       coalesce((SELECT jsonb_object_agg(reason,ratio) FROM reasons), '{}') AS fallback_by_reason,
       avg((status = 'needs_clarification')::int) AS clarification_ratio,
       (SELECT avg(abandoned::int) FROM mature) AS abandonment_ratio,
       avg(has_edits::int) FILTER (WHERE parent_query_id IS NOT NULL) AS adjustment_ratio,
       coalesce((SELECT jsonb_object_agg(category,ratio) FROM success), '{}') AS repair_success,
       percentile_cont(0.5) WITHIN GROUP (ORDER BY elapsed_ms)
           FILTER (WHERE finished_at IS NOT NULL) AS p50_ms,
       percentile_cont(0.95) WITHIN GROUP (ORDER BY elapsed_ms)
           FILTER (WHERE finished_at IS NOT NULL) AS p95_ms,
       coalesce(sum(tokens),0) AS llm_tokens,
       avg((nullif(trim(trace_id),'') IS NOT NULL)::int) AS trace_coverage,
       (SELECT count(*) FROM metadata_stale_mark
        WHERE datasource_id = :source AND resolved_at IS NULL) AS open_stale,
       avg(used_draft::int) FILTER (WHERE row_count IS NOT NULL) AS draft_ratio
FROM turns
""")


def read_metrics(session: Session, *, source: str, tenant: int, days: int) -> Metrics:
    row = (
        session.execute(_METRICS, {"source": source, "tenant": tenant, "days": days})
        .mappings()
        .one()
    )
    return Metrics.model_validate(row)
