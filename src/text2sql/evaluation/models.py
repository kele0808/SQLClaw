"""Durable evaluation history. Store diagnostics, never result rows."""

from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from text2sql.db.models.base import Base


class EvalRun(Base):
    __tablename__ = "eval_run"
    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    dataset_name: Mapped[str] = mapped_column(sa.String(64))
    dataset_hash: Mapped[str] = mapped_column(sa.CHAR(64))
    data_fingerprint: Mapped[str] = mapped_column(sa.CHAR(64))
    target: Mapped[str] = mapped_column(sa.String(16))
    datasource_id: Mapped[str] = mapped_column(sa.String(64))
    release_id: Mapped[int] = mapped_column(sa.BigInteger, sa.ForeignKey("metadata_release.id"))
    predictor: Mapped[str] = mapped_column(sa.String(64))
    git_commit: Mapped[str | None] = mapped_column(sa.String(40))
    status: Mapped[str] = mapped_column(sa.String(16))
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB)
    verdict: Mapped[str] = mapped_column(sa.String(24))
    started_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    requested_by: Mapped[str] = mapped_column(sa.String(128))
    trace_id: Mapped[str | None] = mapped_column(sa.String(64))
    distractors: Mapped[int] = mapped_column(sa.Integer, server_default="0")


class EvalResult(Base):
    __tablename__ = "eval_result"
    id: Mapped[int] = mapped_column(sa.BigInteger, sa.Identity(), primary_key=True)
    run_id: Mapped[int] = mapped_column(sa.BigInteger, sa.ForeignKey("eval_run.id"))
    question_id: Mapped[str] = mapped_column(sa.String(64))
    category: Mapped[str] = mapped_column(sa.String(64))
    expected_behavior: Mapped[str] = mapped_column(sa.String(16))
    actual_behavior: Mapped[str] = mapped_column(sa.String(16))
    plan_mode: Mapped[str | None] = mapped_column(sa.String(32))
    sql: Mapped[str | None] = mapped_column(sa.Text)
    result_match: Mapped[bool | None] = mapped_column(sa.Boolean)
    compare_reason: Mapped[str | None] = mapped_column(sa.String(64))
    inflated: Mapped[bool] = mapped_column(sa.Boolean)
    ir_field_scores: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    assumption_label_present: Mapped[bool] = mapped_column(sa.Boolean)
    clarification_type: Mapped[str | None] = mapped_column(sa.String(64))
    error_category: Mapped[str | None] = mapped_column(sa.String(64))
    query_id: Mapped[str | None] = mapped_column(sa.String(128))
    trace_id: Mapped[str | None] = mapped_column(sa.String(64))
    elapsed_ms: Mapped[int] = mapped_column(sa.Integer)
    llm_input_tokens: Mapped[int] = mapped_column(sa.Integer)
    llm_output_tokens: Mapped[int] = mapped_column(sa.Integer)
    retrieval: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    table_recall: Mapped[float | None] = mapped_column(sa.REAL)
    semantic_recall: Mapped[bool | None] = mapped_column(sa.Boolean)
    failure_stage: Mapped[str | None] = mapped_column(sa.String(16))
    candidate_agreement: Mapped[float | None] = mapped_column(sa.REAL)
    llm_calls: Mapped[int] = mapped_column(sa.Integer)
    context_tokens: Mapped[int] = mapped_column(sa.Integer)
    oracle_violations: Mapped[list[dict[str, str]] | None] = mapped_column(JSONB)
    __table_args__ = (sa.UniqueConstraint("run_id", "question_id"),)
