"""Owner feedback on a persisted query."""

import sqlalchemy as sa
from alembic import op

revision = "0009a"
down_revision = "0009"


def upgrade() -> None:
    op.create_table(
        "query_feedback",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column(
            "query_id", sa.String(40), sa.ForeignKey("query_execution.query_id"), nullable=False
        ),
        sa.Column("rating", sa.String(4), nullable=False),
        sa.Column("comment", sa.String(500)),
        sa.Column("trace_id", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("rating IN ('up','down')", name="rating"),
    )


def downgrade() -> None:
    op.drop_table("query_feedback")
