"""Evaluation runs, results and release linkage."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    op.create_table(
        "eval_run",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True, nullable=False),
        sa.Column("dataset_name", sa.String(64), nullable=False),
        sa.Column("dataset_hash", sa.CHAR(64), nullable=False),
        sa.Column("data_fingerprint", sa.CHAR(64), nullable=False),
        sa.Column("target", sa.String(16), nullable=False),
        sa.Column("datasource_id", sa.String(64), nullable=False),
        sa.Column(
            "release_id", sa.BigInteger, sa.ForeignKey("metadata_release.id"), nullable=False
        ),
        sa.Column("predictor", sa.String(64), nullable=False),
        sa.Column("git_commit", sa.String(40), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("summary", JSONB, nullable=False),
        sa.Column("verdict", sa.String(24), nullable=False),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_by", sa.String(128), nullable=False),
        sa.Column("trace_id", sa.String(64), nullable=True),
        sa.Column("distractors", sa.Integer, server_default="0", nullable=False),
    )
    op.create_table(
        "eval_result",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True, nullable=False),
        sa.Column("run_id", sa.BigInteger, sa.ForeignKey("eval_run.id"), nullable=False),
        sa.Column("question_id", sa.String(64), nullable=False),
        sa.Column("category", sa.String(64), nullable=False),
        sa.Column("expected_behavior", sa.String(16), nullable=False),
        sa.Column("actual_behavior", sa.String(16), nullable=False),
        sa.Column("plan_mode", sa.String(32), nullable=True),
        sa.Column("sql", sa.Text, nullable=True),
        sa.Column("result_match", sa.Boolean, nullable=True),
        sa.Column("compare_reason", sa.String(64), nullable=True),
        sa.Column("inflated", sa.Boolean, nullable=False),
        sa.Column("ir_field_scores", JSONB, nullable=True),
        sa.Column("assumption_label_present", sa.Boolean, nullable=False),
        sa.Column("clarification_type", sa.String(64), nullable=True),
        sa.Column("error_category", sa.String(64), nullable=True),
        sa.Column("query_id", sa.String(128), nullable=True),
        sa.Column("trace_id", sa.String(64), nullable=True),
        sa.Column("elapsed_ms", sa.Integer, nullable=False),
        sa.Column("llm_input_tokens", sa.Integer, nullable=False),
        sa.Column("llm_output_tokens", sa.Integer, nullable=False),
        sa.Column("retrieval", JSONB, nullable=True),
        sa.Column("table_recall", sa.REAL, nullable=True),
        sa.Column("semantic_recall", sa.Boolean, nullable=True),
        sa.Column("failure_stage", sa.String(16), nullable=True),
        sa.Column("candidate_agreement", sa.REAL, nullable=True),
        sa.Column("llm_calls", sa.Integer, nullable=False),
        sa.Column("context_tokens", sa.Integer, nullable=False),
        sa.Column("oracle_violations", JSONB, nullable=True),
        sa.UniqueConstraint("run_id", "question_id"),
    )
    op.create_foreign_key(
        "fk_metadata_release_eval_run_id_eval_run",
        "metadata_release",
        "eval_run",
        ["eval_run_id"],
        ["id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_metadata_release_eval_run_id_eval_run", "metadata_release", type_="foreignkey"
    )
    op.drop_table("eval_result")
    op.drop_table("eval_run")
