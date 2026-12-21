"""Persist every gateway check and execution outcome."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0007"
down_revision = "0006"


def upgrade() -> None:
    op.create_table(
        "query_audit",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("trace_id", sa.String(64), nullable=False),
        sa.Column("query_id", sa.String(128), nullable=False),
        sa.Column("principal_id", sa.BigInteger, nullable=False),
        sa.Column("tenant_id", sa.Integer, nullable=False),
        sa.Column("datasource_id", sa.String(64), nullable=False),
        sa.Column("release_id", sa.BigInteger, nullable=False),
        sa.Column("plan_mode", sa.String(16), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("sql_text", sa.Text, nullable=False),
        sa.Column("executed_sql", sa.Text, nullable=True),
        sa.Column("sql_hash", sa.CHAR(64), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("stage", sa.String(16), nullable=True),
        sa.Column("error_category", sa.String(40), nullable=True),
        sa.Column("row_count", sa.Integer, nullable=True),
        sa.Column("truncated", sa.Boolean, nullable=False),
        sa.Column("elapsed_ms", sa.Integer, nullable=False),
        sa.Column("explain", JSONB, nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )


def downgrade() -> None:
    op.drop_table("query_audit")
