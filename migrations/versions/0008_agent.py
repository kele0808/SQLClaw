"""Store query metadata and ordered node attempts independently of gateway audit."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008"
down_revision = "0007"


def upgrade() -> None:
    op.create_table(
        "query_execution",
        sa.Column("query_id", sa.String(length=40), nullable=False),
        sa.Column("conversation_id", sa.String(length=40), nullable=True),
        sa.Column("parent_query_id", sa.String(length=40), nullable=True),
        sa.Column("turn_index", sa.Integer(), server_default="0", nullable=False),
        sa.Column("principal_id", sa.BigInteger(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("datasource_id", sa.String(length=64), nullable=False),
        sa.Column("release_id", sa.BigInteger(), nullable=True),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("plan_mode", sa.String(length=16), nullable=True),
        sa.Column("fallback_reason", sa.String(length=64), nullable=True),
        sa.Column("ir", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("sql", sa.Text(), nullable=True),
        sa.Column("assumptions", postgresql.JSONB(), nullable=False),
        sa.Column("assumption_label", sa.Text(), nullable=True),
        sa.Column("warnings", postgresql.JSONB(), nullable=False),
        sa.Column("clarification", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("lineage", postgresql.JSONB(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=True),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("repair_count", sa.Integer(), nullable=False),
        sa.Column("llm_input_tokens", sa.Integer(), nullable=False),
        sa.Column("llm_output_tokens", sa.Integer(), nullable=False),
        sa.Column("llm_calls", sa.Integer(), nullable=False),
        sa.Column("candidate_agreement", sa.REAL(), nullable=True),
        sa.Column("retrieval", postgresql.JSONB(), nullable=False),
        sa.Column("elapsed_ms", sa.Integer(), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.Column("auto_execute", sa.Boolean(), nullable=False),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("query_id", name=op.f("pk_query_execution")),
    )
    op.create_table(
        "query_trace_event",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("query_id", sa.String(length=40), nullable=False),
        sa.Column("trace_id", sa.String(length=64), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("node", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("elapsed_ms", sa.Integer(), nullable=False),
        sa.Column("llm_task", sa.String(length=32), nullable=True),
        sa.Column("llm_model", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("error_category", sa.String(length=64), nullable=True),
        sa.Column("detail", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["query_id"],
            ["query_execution.query_id"],
            name=op.f("fk_query_trace_event_query_id_query_execution"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_query_trace_event")),
        sa.UniqueConstraint("query_id", "seq", name=op.f("uq_query_trace_event_query_id")),
    )


def downgrade() -> None:
    op.drop_table("query_trace_event")
    op.drop_table("query_execution")
